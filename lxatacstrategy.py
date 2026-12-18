import enum
from typing import TYPE_CHECKING

import attr
from labgrid import step, target_factory
from labgrid.driver import (
    AndroidFastbootDriver,
    BareboxDriver,
    DFUDriver,
    HTTPProviderDriver,
    LXAIOBusPIODriver,
    ShellDriver,
)
from labgrid.protocol import ConsoleProtocol, DigitalOutputProtocol, PowerProtocol
from labgrid.resource import NetworkService
from labgrid.step import Step
from labgrid.strategy import Strategy, StrategyError
from labgrid.strategy.common import never_retry
from pexpect import TIMEOUT

if TYPE_CHECKING:
    from lxatac_eet import LxatacEETDriver

# Possible state transitions:
#
#            +--------+------------+----------+
#            v        v            v          |
# unknown -> off -1-> bootstrap -> barebox -> shell
#
# 1) Via bootstrap() but only once


class Status(enum.Enum):
    unknown = 0
    off = 1
    bootstrap = 2
    barebox = 3
    shell = 4


@target_factory.reg_driver
@attr.s(eq=False)
class LXATACStrategy(Strategy):
    """
    LXATACStrategy - Strategy to bootstrap the LAG LXATAC's rootfs and switch to barebox and shell.
    """

    bindings = {
        "dfu_mode": DigitalOutputProtocol,
        "httpprovider": HTTPProviderDriver,
        "power": PowerProtocol,
        "console": ConsoleProtocol,
        "dfu": DFUDriver,
        "fastboot": AndroidFastbootDriver,
        "barebox": BareboxDriver,
        "shell": ShellDriver,
        "network": NetworkService,
        "eet": {"LxatacEETDriver", None},
        "ethmux": {LXAIOBusPIODriver, None},
    }
    dfu_mode: DigitalOutputProtocol
    httpprovider: HTTPProviderDriver
    power: PowerProtocol
    console: ConsoleProtocol
    dfu: DFUDriver
    fastboot: AndroidFastbootDriver
    barebox: BareboxDriver
    shell: ShellDriver
    network: NetworkService
    eet: "LxatacEETDriver | None"
    ethmux: LXAIOBusPIODriver | None

    status = attr.ib(default=Status.unknown)
    mmc_bootstrapped = attr.ib(default=False)
    first_boot = attr.ib(default=True)

    @property
    def target_hostname(self) -> str:
        fqdn = self.network.address
        hostname = fqdn.split(".", maxsplit=1)[0] if "." in fqdn else fqdn
        return hostname

    @step()
    def bootstrap(self) -> None:
        self.transition(Status.off)

        self.dfu_mode.set(True)
        self.power.cycle()

        self.target.activate(self.dfu)

        # download tf-a to "FSBL"
        tfa_img = self.target.env.config.get_image_path("tfa")
        self.dfu.download(1, tfa_img)

        # download emmc-boot-image to "Partition3"
        mmc_boot_fip_img = self.target.env.config.get_image_path("mmc_boot_fip")
        self.dfu.download(3, mmc_boot_fip_img)
        self.dfu.detach(0)

        self.target.deactivate(self.dfu)

        self.target.activate(self.barebox)
        self.target.activate(self.fastboot)

        # write eMMC user partition
        mmc_img = self.target.env.config.get_image_path("mmc")
        self.fastboot.flash("mmc", mmc_img)

        # write eMMC boot partition
        mmc_boot_img = self.target.env.config.get_image_path("mmc_boot")
        self.fastboot.flash("bbu-mmc", mmc_boot_img)

        self.target.deactivate(self.fastboot)
        self.target.deactivate(self.barebox)

        self.dfu_mode.set(False)

        self.mmc_bootstrapped = True
        self.first_boot = True

    @step()
    def wait_online(self) -> None:
        self.shell.poll_until_success("ping -c1 _gateway", timeout=60.0)

        # Also make sure we have accurate time, so that TLS works.
        self.shell.run_check("chronyc waitsync", timeout=120.0)

    @step()
    def wait_system_ready(self) -> None:
        try:
            # Wait up to 90s for the device to startup completely:
            _, _, returncode = self.shell.run("systemctl is-system-running --wait", timeout=90)
        except TIMEOUT:
            # Interrupt the blocking command and show what the boot is still waiting for
            self.console.sendcontrol("c")
            [stdout], _, _ = self.shell.run("systemctl is-system-running")
            self.logger.error("Waiting for is-system-running timed out. System State: %s", stdout)
            self.logger.error("List of jobs:")
            stdout, _, _ = self.shell.run("systemctl list-jobs --no-legend --plain --no-pager")
            for line in stdout:
                self.logger.error("%s", line)
            # In this case the boot took very long. Mark the strategy as broken.
            raise

        if returncode != 0:
            # A degraded system is good enough to run tests on. test_system_running() will catch it.
            # Gather information about failed units:
            [stdout], _, _ = self.shell.run("systemctl is-system-running")
            self.logger.error("Waiting for is-system-running returned non-zero. System State: %s", stdout)
            self.logger.error("List of failed units:")
            stdout, _, _ = self.shell.run("systemctl list-units --failed --no-legend --plain --no-pager")
            for line in stdout:
                self.logger.error("%s", line)

    @never_retry
    @step(args=["status"])
    def transition(self, status: str | Status, *, step: Step) -> None:
        if not isinstance(status, Status):
            status = Status[status]

        if status == Status.unknown:
            raise StrategyError(f"can not transition to {status}")

        elif status == self.status:
            step.skip("nothing to do")
            return

        elif status == Status.off:
            if self.status == Status.shell:
                # Cleanly shut down the labgrid exporter to help the
                # coordinator clean up stale resources.
                self.shell.run("timeout 80 systemctl stop labgrid-exporter", timeout=90)

                # Sync all pending changes to eMMC before switching off power
                self.shell.run_check("sync")

            self.target.deactivate(self.barebox)
            self.target.deactivate(self.shell)
            self.target.deactivate(self.fastboot)

            self.target.activate(self.power)
            self.power.off()

            # assure the board is not jumpered for dfu mode
            self.target.activate(self.dfu_mode)
            self.dfu_mode.set(False)

            self.target.activate(self.console)

            self.activate_optionals()

        elif status == Status.bootstrap:
            self.transition(Status.off)

            if not self.mmc_bootstrapped:
                self.bootstrap()

        elif status == Status.barebox:
            self.transition(Status.bootstrap)

            # cycle power
            self.power.cycle()
            # interrupt barebox
            self.target.activate(self.barebox)
            self.barebox.run_check("global linux.bootargs.loglevel=loglevel=6")

        elif status == Status.shell:
            # transition to barebox
            self.transition(Status.barebox)

            self.barebox.boot("")
            self.barebox.await_boot()

            # The first boot takes quite some time because the eMMC is
            # re-partitioned, filesystems are created and then the TAC reboots.
            # Subsequent boots are faster and do not need the long timeout.
            self.shell.login_timeout = 300 if self.first_boot else 60

            self.target.activate(self.shell)
            self.wait_system_ready()

            # Deactivate automatic update installation:
            # With no update channels configured the tacd will never enable the automatic installation in RAUC.
            self.shell.run(
                'if [ -d "/usr/share/tacd/update_channels" ]; then mv "/usr/share/tacd/update_channels" '
                '"/usr/share/tacd/update_channels.deactivated" && systemctl restart tacd.service; fi'
            )

            if self.first_boot:
                # Devices will be shipped with a certificate configured.
                # Let's do the same in our testing environment.
                # (After installation via RAUC the new bundle will activate the matching certificate itself.)
                cert = (
                    "pengutronix.cert.pem"
                    if "ptx-flavor" in self.target.env.get_target_features()
                    else "devel.cert.pem"
                )
                self.shell.run_check(f"rauc-enable-cert {cert}")

            self.wait_online()

            # Use shorter boot timeout for subsequent boots.
            self.first_boot = False

        else:
            raise StrategyError(f"no transition found from {self.status} to {status}")

        self.status = status

    @never_retry
    @step(args=["status"])
    def force(self, status: str | Status) -> None:
        if not isinstance(status, Status):
            status = Status[status]

        self.target.activate(self.power)
        self.target.activate(self.console)
        self.activate_optionals()

        if status == Status.barebox:
            self.target.activate(self.barebox)
        elif status == Status.shell:
            self.target.activate(self.shell)
        elif status == Status.bootstrap:
            pass
        else:
            raise StrategyError(f"can not force state {status}")

        self.mmc_bootstrapped = True
        self.status = status

    @step()
    def activate_optionals(self) -> None:
        if self.eet:
            self.target.activate(self.eet)
        if self.ethmux:
            self.target.activate(self.ethmux)
            self.ethmux.set(True)  # Connect upstream Ethernet to Lab network as default

    def postmortem_info(self) -> dict[str, list[str]]:
        pm_info: dict[str, list[str]] = {"status": [self.status.name]}

        def get_info(shell: ShellDriver | BareboxDriver, command: str) -> None:
            pm_info[command] = shell.run_check(command)

        if self.status == Status.barebox:
            get_info(self.barebox, "version")
            get_info(self.barebox, "mount")
            get_info(self.barebox, "global")
            get_info(self.barebox, "nv")
            get_info(self.barebox, "dmesg")
        elif self.status == Status.shell:
            get_info(self.shell, "uname -a")
            get_info(self.shell, "cat /etc/os-release")
            get_info(self.shell, "cat /etc/buildinfo")
            get_info(self.shell, "dmesg -l 5")
            get_info(self.shell, "findmnt")
            get_info(self.shell, "lsns")
            get_info(self.shell, "ip -brief address")
            get_info(self.shell, "ip -brief route")
            get_info(self.shell, "ip -brief -6 route")
            get_info(self.shell, "df --human-readable")
            get_info(self.shell, "free -m")
            get_info(self.shell, "systemctl list-units --failed --no-pager")
            get_info(self.shell, "rauc status")

        return pm_info
