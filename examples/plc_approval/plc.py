"""A simulated curing-oven PLC that speaks real Modbus TCP, plus the client half.

Only what the demo needs: function 3 (read holding registers) and 6 (write single register).
Like most Modbus devices it has no authentication: anything that can reach the port can write.
That is deliberate. It is why the gateway also watches for changes it did not make.
"""
from __future__ import annotations

import asyncio
import itertools
import struct

REG_SETPOINT = 0  # tenths of a degree F, read/write
REG_ACTUAL = 1    # tenths of a degree F, read only
UNIT = 1
TIME_CONSTANT_S = 9.0  # far faster than a real oven, so a room can watch it move

_ILLEGAL_FUNCTION, _ILLEGAL_ADDRESS = 1, 2
_transaction_ids = itertools.count(1)


class ModbusError(Exception):
    """The PLC refused a request or could not be reached."""


class OvenPLC:
    def __init__(self, setpoint_f: float) -> None:
        self.setpoint = round(setpoint_f * 10)
        self._actual = float(self.setpoint)
        self._server: asyncio.Server | None = None
        self._physics: asyncio.Task | None = None
        self.port = 0

    async def start(self, port: int = 0) -> None:
        self._server = await asyncio.start_server(self._serve, "127.0.0.1", port)
        self.port = self._server.sockets[0].getsockname()[1]
        self._physics = asyncio.create_task(self._run_physics())

    async def stop(self) -> None:
        if self._physics:
            self._physics.cancel()
        if self._server:
            self._server.close()

    async def _run_physics(self, dt: float = 0.25) -> None:
        for tick in itertools.count():
            self._actual += (self.setpoint - self._actual) * dt / TIME_CONSTANT_S
            self._ripple = 4 if tick % 6 < 3 else -4  # heater cycling
            await asyncio.sleep(dt)

    _ripple = 0

    def _handle(self, pdu: bytes) -> bytes:
        function = pdu[0]
        if function not in (3, 6) or len(pdu) != 5:
            return bytes([function | 0x80, _ILLEGAL_FUNCTION])
        address, value = struct.unpack(">HH", pdu[1:])
        if function == 3:
            registers = [self.setpoint, round(self._actual) + self._ripple]
            chunk = registers[address:address + value]
            if value == 0 or len(chunk) != value:
                return bytes([0x83, _ILLEGAL_ADDRESS])
            return struct.pack(f">BB{value}H", 3, 2 * value, *chunk)
        if address != REG_SETPOINT:
            return bytes([0x86, _ILLEGAL_ADDRESS])
        self.setpoint = value
        return pdu  # function 6 echoes the request

    async def _serve(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        try:
            while True:
                transaction, protocol, length, unit = struct.unpack(">HHHB", await reader.readexactly(7))
                if not 2 <= length <= 254:
                    break
                reply = self._handle(await reader.readexactly(length - 1))
                writer.write(struct.pack(">HHHB", transaction, protocol, len(reply) + 1, unit) + reply)
                await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


async def _request(port: int, pdu: bytes) -> bytes:
    async def exchange() -> bytes:
        reader, writer = await asyncio.open_connection("127.0.0.1", port)
        try:
            transaction = next(_transaction_ids) & 0xFFFF
            writer.write(struct.pack(">HHHB", transaction, 0, len(pdu) + 1, UNIT) + pdu)
            await writer.drain()
            got, _, length, _ = struct.unpack(">HHHB", await reader.readexactly(7))
            reply = await reader.readexactly(length - 1)
            if got != transaction:
                raise ModbusError("reply is for a different request")
            return reply
        finally:
            writer.close()

    try:
        reply = await asyncio.wait_for(exchange(), timeout=3)
    except (OSError, TimeoutError, asyncio.IncompleteReadError) as exc:
        raise ModbusError(f"PLC unreachable: {exc}") from exc
    if reply[0] & 0x80:
        raise ModbusError(f"PLC refused function {pdu[0]} (exception {reply[1]})")
    return reply


async def read_oven(port: int) -> tuple[float, float]:
    """(setpoint, actual) in degrees F."""
    reply = await _request(port, struct.pack(">BHH", 3, REG_SETPOINT, 2))
    setpoint, actual = struct.unpack(">HH", reply[2:6])
    return setpoint / 10, actual / 10


async def write_setpoint(port: int, setpoint_f: float) -> None:
    await _request(port, struct.pack(">BHH", 6, REG_SETPOINT, round(setpoint_f * 10)))
