#!/usr/bin/env python3

"""Simulated LXA IOBus 4DO-3DI-3AI node

Attaches to a SocketCAN interface and behaves like a 4DO-3DI-3AI node towards
an lxa-iobus-server. This file only needs the Python standard library,
so it can be copied to a device and run there:

    $ ./iobus-sim-node.py can0 --serial 1234

The node shows up in the server as "4DO-3DI-3AI-00005.01234".

The interface can either be a virtual one (vcan) or a real one.
A real bus needs at least one other active device that acknowledges frames.

Simulated behaviour:

  - The inputs IN0-IN2 follow the outputs OUT0-OUT2.
  - The analog inputs return fixed values.
  - Entering the bootloader reboots the node. Flashing is not simulated.

Like the real firmware, the node gives up its node id and becomes discoverable
again if the server does not access any object for 30 seconds.

Strings and abort codes are derived from the server implementation and may
differ from those of the real firmware.
"""

import argparse
import errno
import logging
import socket
import struct
import sys
import time

logger = logging.getLogger("iobus-sim-node")

# struct can_frame: id, length, padding, data
CAN_FRAME = struct.Struct("=IB3x8s")

# From linux/can.h. socket.CAN_EFF_FLAG is negative on 32 bit systems,
# so the constants from the socket module can not be used here.
CAN_EFF_FLAG = 0x80000000
CAN_RTR_FLAG = 0x40000000
CAN_SFF_MASK = 0x7FF

LSS_RESPONSE_ID = 0x7E4
LSS_REQUEST_ID = 0x7E5
SDO_RESPONSE_ID = 0x580
SDO_REQUEST_ID = 0x600

LSS_SWITCH_MODE_GLOBAL = 0x04
LSS_CONFIGURE_NODE_ID = 0x11
LSS_IDENTIFY_SLAVE = 0x4F
LSS_FAST_SCAN = 0x51

LSS_MODE_OPERATION = 0
LSS_MODE_CONFIGURATION = 1

LSS_FAST_SCAN_RESET = 0x80
LSS_NODE_ID_INVALID = 255

ABORT_TOGGLE = 0x05030000
ABORT_COMMAND = 0x05040001
ABORT_WRITE_ONLY = 0x06010001
ABORT_READ_ONLY = 0x06010002
ABORT_NO_OBJECT = 0x06020000
ABORT_LENGTH = 0x06070010
ABORT_NO_SUB_INDEX = 0x06090011
ABORT_GENERAL = 0x08000000

VENDOR_ID = 0x507
PRODUCT_ID = 2
REVISION = 3

IDENTITY_INDEX = 0x1018

BOOTLOADER_KEY = 0x12345678

# How long the node stays silent after a reboot. This is long enough for the
# server, which polls every two seconds, to notice that the node is gone.
REBOOT_DURATION = 5

# Give up the node id after this many seconds without an object access, checked
# at least once per period. Both values are the ones used by the firmware.
SERVER_TIMEOUT = 30
SERVER_TIMEOUT_CHECK_PERIOD = 0.5

# Fixed voltages in the order VIN, AIN0, AIN1, AIN2.
# The scale is a power of two so that the results are exact.
ADC_SCALE = 1 / 1024
ADC_VOLTAGES = (12.0, 1.0, 2.0, 3.0)


class SdoError(Exception):
    def __init__(self, code):
        super().__init__(f"SDO abort 0x{code:08x}")
        self.code = code


class Reboot(Exception):
    pass


def u32(value):
    return struct.pack("<L", value)


class Objects:
    """The object directory of a 4DO-3DI-3AI node"""

    def __init__(self, lss_address):
        serial = lss_address[3]

        self.outputs = 0
        self.locator = 0
        self.server_timeout_enabled = True

        # Set on every read or write, even if it fails. Used for the server timeout.
        # Like in the firmware, reading the identity does not count.
        self.accessed = False

        protocols = (0x2001, 0x2100, 0x2101, 0x210C, 0x2ADC, 0x2B07, 0x2C1D, 0x2D06)

        # Made up, but unique per serial number. Starts with "SIM" in ASCII.
        chip_uid = (0x53494D00, 0, 0, serial)

        # (index, sub index) -> bytes or a function that returns bytes
        self.readable = {
            (0x1008, 0): b"4DO-3DI-3AI (simulated)",
            (0x1009, 0): b"simulated",
            # The server takes the version from the second word and offers
            # an update if it is older than the bundled firmware.
            (0x100A, 0): b"simulated 0.6.0",
            # Identity: number of entries, followed by the LSS address
            (IDENTITY_INDEX, 0): u32(len(lss_address)),
            # Supported protocols
            (0x2000, 0): u32(len(protocols)),
            # Version info
            (0x2001, 0): u32(1),
            (0x2001, 1): u32(1),
            (0x2001, 2): f"00005.{serial:05}".encode(),
            (0x2001, 3): b"Linux Automation GmbH",
            (0x2001, 5): b'{"simulated": true}',
            # Outputs: two sub indices per channel, pin count, state
            (0x2100, 0): u32(2),
            (0x2100, 1): u32(4),
            (0x2100, 2): lambda: u32(self.outputs),
            # Inputs: two sub indices per channel, pin count, state
            (0x2101, 0): u32(2),
            (0x2101, 1): u32(3),
            (0x2101, 2): lambda: u32(self.outputs & 0b111),
            # Locator
            (0x210C, 1): lambda: u32(self.locator),
            # ADC: channel count, protocol version
            (0x2ADC, 0): u32(len(ADC_VOLTAGES)),
            (0x2ADC, 1): u32(1),
            # Server timeout: protocol version, enabled
            (0x2D06, 0): u32(1),
            (0x2D06, 1): lambda: bytes([self.server_timeout_enabled]),
        }

        for i, protocol in enumerate(protocols):
            self.readable[0x2000, i + 1] = u32(protocol)

        for i, value in enumerate(lss_address):
            self.readable[IDENTITY_INDEX, i + 1] = u32(value)

        for i, value in enumerate(chip_uid):
            self.readable[0x2C1D, i] = u32(value)

        for i, voltage in enumerate(ADC_VOLTAGES):
            base = (i + 1) * 4
            self.readable[0x2ADC, base] = struct.pack("<H", round(voltage / ADC_SCALE))
            self.readable[0x2ADC, base + 1] = struct.pack("<l", 0)
            self.readable[0x2ADC, base + 2] = struct.pack("<f", ADC_SCALE)

        # (index, sub index) -> function that takes the written bytes
        self.writable = {
            (0x2100, 2): self._set_outputs,
            (0x210C, 1): self._set_locator,
            (0x2B07, 0): self._enter_bootloader,
            (0x2D06, 1): self._set_server_timeout,
        }

    @staticmethod
    def _parse_u32(data):
        if len(data) != 4:
            raise SdoError(ABORT_LENGTH)

        return struct.unpack("<L", data)[0]

    def _set_outputs(self, data):
        value = self._parse_u32(data)

        # The upper half selects which pins to change,
        # the lower half contains their new state.
        mask = (value >> 16) & 0b1111

        self.outputs = (self.outputs & ~mask) | (value & mask)
        logger.info("outputs: %s", " ".join(f"OUT{i}={self.outputs >> i & 1}" for i in range(4)))

    def _set_locator(self, data):
        self.locator = int(self._parse_u32(data) != 0)
        logger.info("locator: %s", "on" if self.locator else "off")

    def _enter_bootloader(self, data):
        if self._parse_u32(data) != BOOTLOADER_KEY:
            raise SdoError(ABORT_GENERAL)

        raise Reboot

    def _set_server_timeout(self, data):
        # The firmware only looks at the first byte
        if not data:
            raise SdoError(ABORT_LENGTH)

        self.server_timeout_enabled = data[0] != 0
        logger.info("server timeout: %s", "enabled" if self.server_timeout_enabled else "disabled")

    def _missing(self, index):
        known = any(index == i for i, _ in (*self.readable, *self.writable))

        return SdoError(ABORT_NO_SUB_INDEX if known else ABORT_NO_OBJECT)

    def read(self, index, sub_index):
        self.accessed = index != IDENTITY_INDEX
        key = (index, sub_index)

        if key not in self.readable:
            raise SdoError(ABORT_WRITE_ONLY) if key in self.writable else self._missing(index)

        value = self.readable[key]

        return value() if callable(value) else value

    def check_writable(self, index, sub_index):
        key = (index, sub_index)

        if key not in self.writable:
            raise SdoError(ABORT_READ_ONLY) if key in self.readable else self._missing(index)

    def write(self, index, sub_index, data):
        self.accessed = True
        self.check_writable(index, sub_index)
        self.writable[index, sub_index](data)


class SdoServer:
    """Handles SDO transfers. Takes and returns the 8 data bytes of a CAN frame."""

    def __init__(self, objects):
        self.objects = objects

        # The object that is currently being transferred
        self.index = 0
        self.sub_index = 0

        self._end_transfer()

    def _end_transfer(self):
        self.upload = None
        self.download = None
        self.toggle = 0

    def handle(self, data):
        command = data[0] >> 5

        handlers = {
            0: self._download_segment,
            1: self._initiate_download,
            2: self._initiate_upload,
            3: self._upload_segment,
        }

        if command == 4:
            # The server aborted the transfer. This is not answered.
            self._end_transfer()
            return None

        if command in (1, 2):
            # A new transfer implicitly ends the previous one
            self._end_transfer()
            self.index, self.sub_index = struct.unpack_from("<HB", data, 1)

        try:
            if command not in handlers:
                raise SdoError(ABORT_COMMAND)

            return handlers[command](data)

        except SdoError as e:
            logger.info("sdo: 0x%04x/%d: %s", self.index, self.sub_index, e)
            self._end_transfer()

            return struct.pack("<BHBL", 4 << 5, self.index, self.sub_index, e.code)

    def _initiate_upload(self, _data):
        value = self.objects.read(self.index, self.sub_index)

        if 1 <= len(value) <= 4:
            # Expedited transfer, the value fits into this frame
            command = (2 << 5) | ((4 - len(value)) << 2) | 0b11
            return struct.pack("<BHB4s", command, self.index, self.sub_index, value)

        self.upload = value

        return struct.pack("<BHBL", (2 << 5) | 0b01, self.index, self.sub_index, len(value))

    def _check_toggle(self, data):
        toggle = (data[0] >> 4) & 1

        if toggle != self.toggle:
            raise SdoError(ABORT_TOGGLE)

        self.toggle ^= 1

        return toggle

    def _upload_segment(self, data):
        if self.upload is None:
            raise SdoError(ABORT_COMMAND)

        toggle = self._check_toggle(data)

        segment, self.upload = self.upload[:7], self.upload[7:]
        complete = not self.upload

        if complete:
            self._end_transfer()

        return struct.pack("<B7s", (toggle << 4) | ((7 - len(segment)) << 1) | complete, segment)

    def _initiate_download(self, data):
        expedited = data[0] & 0b10
        has_size = data[0] & 0b01

        if expedited:
            unused = (data[0] >> 2) & 0b11 if has_size else 0
            self.objects.write(self.index, self.sub_index, data[4 : 8 - unused])
        else:
            self.objects.check_writable(self.index, self.sub_index)
            self.download = b""

        return struct.pack("<BHB4x", 3 << 5, self.index, self.sub_index)

    def _download_segment(self, data):
        if self.download is None:
            raise SdoError(ABORT_COMMAND)

        toggle = self._check_toggle(data)
        unused = (data[0] >> 1) & 0b111
        complete = data[0] & 1

        self.download += data[1 : 8 - unused]

        # None of the objects is longer than this
        if len(self.download) > 4:
            raise SdoError(ABORT_LENGTH)

        if complete:
            value = self.download
            self._end_transfer()
            self.objects.write(self.index, self.sub_index, value)

        return struct.pack("<B7x", (1 << 5) | (toggle << 4))


class Node:
    """Protocol logic of the node. Does not perform any I/O."""

    def __init__(self, serial):
        self.lss_address = (VENDOR_ID, PRODUCT_ID, REVISION, serial)
        self.silent_until = 0

        self._reset()

    def _reset(self):
        self.mode = LSS_MODE_OPERATION
        self.node_id = None
        self.last_access = 0

        # The part of the LSS address that the fast scan currently looks at
        self.scan_position = 0

        self.objects = Objects(self.lss_address)
        self.sdo = SdoServer(self.objects)

    def tick(self, now):
        """Handle timeouts. Has to be called regularly."""

        if self.node_id is None or not self.objects.server_timeout_enabled:
            return

        if now - self.last_access > SERVER_TIMEOUT:
            # Only the node id is lost. Outputs and locator keep their state.
            logger.warning("no object access for %d s, giving up the node id", SERVER_TIMEOUT)
            self.node_id = None

    def handle(self, can_id, data, now):
        """Process a received frame. Returns a (can_id, data) response or None."""

        if now < self.silent_until or len(data) != 8:
            return None

        if can_id == LSS_REQUEST_ID:
            response = self._handle_lss(data, now)

            return None if response is None else (LSS_RESPONSE_ID, response)

        if self.node_id is not None and can_id == SDO_REQUEST_ID + self.node_id:
            self.objects.accessed = False

            try:
                response = self.sdo.handle(data)
            except Reboot:
                # The real node resets immediately, without sending a response
                logger.info("entering the bootloader is simulated as a reboot")
                self._reset()
                self.silent_until = now + REBOOT_DURATION

                return None

            if self.objects.accessed:
                self.last_access = now

            return None if response is None else (SDO_RESPONSE_ID + self.node_id, response)

        return None

    def _handle_lss(self, data, now):
        command = data[0]

        if command == LSS_SWITCH_MODE_GLOBAL:
            # This is an unconfirmed service, so there is no response
            if data[1] in (LSS_MODE_OPERATION, LSS_MODE_CONFIGURATION):
                self.mode = data[1]

        elif command == LSS_CONFIGURE_NODE_ID and self.mode == LSS_MODE_CONFIGURATION:
            return self._configure_node_id(data[1], now)

        elif command == LSS_FAST_SCAN and self.node_id is None and self.mode == LSS_MODE_OPERATION:
            return self._fast_scan(*struct.unpack_from("<LBBB", data, 1))

        return None

    def _configure_node_id(self, node_id, now):
        error = 0

        if node_id == LSS_NODE_ID_INVALID:
            logger.info("node id cleared by the server")
            self.node_id = None
        elif 1 <= node_id <= 127:
            logger.info("got node id %d", node_id)
            self.node_id = node_id
            self.last_access = now
        else:
            error = 1

        return struct.pack("<BB6x", LSS_CONFIGURE_NODE_ID, error)

    def _fast_scan(self, id_number, bit_checked, lss_sub, lss_next):
        response = struct.pack("<B7x", LSS_IDENTIFY_SLAVE)

        if bit_checked == LSS_FAST_SCAN_RESET:
            self.scan_position = 0
            return response

        if bit_checked > 31 or lss_sub > 3 or lss_sub != self.scan_position:
            return None

        # Only the bits from bit_checked upwards are compared
        if (self.lss_address[lss_sub] ^ id_number) >> bit_checked:
            return None

        if bit_checked == 0 and lss_next != lss_sub:
            if lss_sub == 3:
                # The complete address matches, so this node is selected
                logger.info("selected by fast scan")
                self.mode = LSS_MODE_CONFIGURATION
                self.scan_position = 0
            else:
                self.scan_position = lss_next

        return response


def open_socket(interface):
    sock = socket.socket(socket.AF_CAN, socket.SOCK_RAW, socket.CAN_RAW)

    # Pairs of id and mask. Only receive standard data frames with LSS
    # requests or SDO requests for any node id.
    flags = CAN_EFF_FLAG | CAN_RTR_FLAG
    filters = struct.pack(
        "=4I",
        LSS_REQUEST_ID,
        CAN_SFF_MASK | flags,
        SDO_REQUEST_ID,
        0x780 | flags,
    )
    sock.setsockopt(socket.SOL_CAN_RAW, socket.CAN_RAW_FILTER, filters)

    sock.bind((interface,))
    sock.settimeout(SERVER_TIMEOUT_CHECK_PERIOD)

    return sock


def run(sock, node):
    while True:
        try:
            frame = sock.recv(CAN_FRAME.size)
        except TimeoutError:
            frame = None

        now = time.monotonic()
        node.tick(now)

        if frame is None:
            continue

        can_id, length, data = CAN_FRAME.unpack(frame)
        data = data[:length]
        logger.debug("rx: %03x %s", can_id, data.hex(" "))

        response = node.handle(can_id, data, now)

        if response is None:
            continue

        can_id, data = response
        logger.debug("tx: %03x %s", can_id, data.hex(" "))

        try:
            sock.send(CAN_FRAME.pack(can_id, len(data), data))
        except OSError as e:
            # The transmit queue is full, e.g. because nobody acknowledges
            # our frames. The server will notice the missing response.
            if e.errno != errno.ENOBUFS:
                raise

            logger.warning("transmit queue is full, dropping a response. Is another device on the bus?")


def serial_number(text):
    value = int(text, 10)

    if not 0 <= value <= 0xFFFFFFFF:
        raise ValueError

    return value


def main():
    parser = argparse.ArgumentParser(description="Simulate an LXA IOBus 4DO-3DI-3AI node on a SocketCAN interface")
    parser.add_argument("interface", help="SocketCAN interface to attach to, e.g. can0 or vcan0")
    parser.add_argument(
        "--serial",
        type=serial_number,
        required=True,
        help="Decimal serial number of the node. Has to be unique on the bus.",
    )
    parser.add_argument("-l", "--log-level", choices=["DEBUG", "INFO", "WARNING", "ERROR"], default="INFO")
    args = parser.parse_args()

    logging.basicConfig(level=args.log_level, format="%(asctime)s %(levelname)s: %(message)s")

    try:
        with open_socket(args.interface) as sock:
            logger.info("simulating 4DO-3DI-3AI-00005.%05d on %s", args.serial, args.interface)
            run(sock, Node(args.serial))
    except OSError as e:
        sys.exit(f"error: CAN interface {args.interface}: {e.strerror or e}")
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
