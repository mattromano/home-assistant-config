#!/usr/bin/env python3
"""tvpi relay: the old Pi 3 next to the TV, as a plain Raspberry Pi OS box (no Home Assistant).

It does the two jobs the 8gigapi can't do from where it sits:
  * Govee H6182 TV light strip over Bluetooth (the 8gigapi is out of range).
  * The AM2302/DHT22 living-room temperature and humidity sensor wired to GPIO 4.

HTTP on the LAN (default port 8099):
  POST /govee    {"args": "color R G B" | "power on|off" | "brightness 0-100"}  -> 202, sent in the background
  GET  /climate  {"temperature_c", "temperature_f", "humidity", "updated"}       (last good reading)
  GET  /health   connection state and counters

Bluetooth: one connection is kept open while colors are flowing (with Govee's keep-alive packet every
2 s) and dropped after IDLE_S without commands, so the Govee phone app can still connect. Commands are
latest-wins: a color that's overtaken before it's sent is skipped.

The sensor is read through the kernel's dht11 driver (dtoverlay=dht11,gpiopin=4 in config.txt; it also
handles the DHT22/AM2302), so no GPIO library is needed. Single reads fail often; the last good one is kept.

Config (environment, /etc/tvpi-relay.env): GOVEE_MAC (required for the strip), PORT, IDLE_S.
"""
import asyncio, glob, json, logging, os, time

from bleak import BleakClient

MAC = os.environ.get("GOVEE_MAC", "")
CHAR = os.environ.get("GOVEE_CHAR", "00010203-0405-0607-0809-0a0b0c0d2b11")  # Govee write characteristic
PORT = int(os.environ.get("PORT", "8099"))
IDLE_S = float(os.environ.get("IDLE_S", "120"))
KEEPALIVE_S = 2.0
CLIMATE_EVERY_S = 30

log = logging.getLogger("tvpi")


def packet(*payload):
    """Govee packet: payload, zero padded to 19 bytes, then an XOR checksum byte."""
    b = list(payload) + [0] * (19 - len(payload))
    c = 0
    for x in b: c ^= x
    return bytes(b + [c])


KEEPALIVE = packet(0xAA, 0x01)


def command(args):
    a = args.split()
    if not a: raise ValueError("empty command")
    if a[0] == "color" and len(a) == 4:
        r, g, bl = (max(0, min(255, int(float(x)))) for x in a[1:])
        return packet(0x33, 0x05, 0x02, r, g, bl)
    if a[0] == "power" and len(a) == 2 and a[1] in ("on", "off"):
        return packet(0x33, 0x01, 1 if a[1] == "on" else 0)
    if a[0] == "brightness" and len(a) == 2:
        return packet(0x33, 0x04, max(0, min(100, int(float(a[1])))) * 255 // 100)
    raise ValueError("usage: color R G B | power on|off | brightness 0-100")


class Strip:
    def __init__(self):
        self.want = None            # (packet, args) newest command not yet sent
        self.wake = asyncio.Event()
        self.client = None
        self.last_cmd = 0.0
        self.stats = {"sent": 0, "failed": 0, "skipped": 0, "connects": 0, "lastOk": None, "lastError": None}

    def submit(self, args):
        pkt = command(args)
        if self.want is not None: self.stats["skipped"] += 1
        self.want = (pkt, args)
        self.last_cmd = time.time()
        self.wake.set()

    async def connected(self):
        if self.client and self.client.is_connected: return self.client
        self.client = BleakClient(MAC, timeout=15)
        await self.client.connect()
        self.stats["connects"] += 1
        log.info("connected to strip")
        return self.client

    async def drop(self):
        if self.client:
            try: await self.client.disconnect()
            except Exception: pass
        self.client = None

    async def run(self):
        while True:
            try:
                await asyncio.wait_for(self.wake.wait(), KEEPALIVE_S)
            except asyncio.TimeoutError:
                pass
            self.wake.clear()
            if self.want:
                await self.send_newest()
            elif self.client and self.client.is_connected:
                if time.time() - self.last_cmd > IDLE_S:
                    log.info("idle, disconnecting"); await self.drop()
                else:
                    try: await self.client.write_gatt_char(CHAR, KEEPALIVE, response=False)
                    except Exception as e: log.info("keep-alive failed: %s", e); await self.drop()

    async def send_newest(self):
        for attempt in range(4):
            pkt, args = self.want
            try:
                c = await self.connected()
                await c.write_gatt_char(CHAR, pkt, response=True)
                if self.want and self.want[0] == pkt: self.want = None
                self.stats["sent"] += 1; self.stats["lastOk"] = time.strftime("%Y-%m-%dT%H:%M:%S")
                log.info("%s ok", args)
                if not self.want: return
            except Exception as e:
                self.stats["lastError"] = f"{time.strftime('%H:%M:%S')} {type(e).__name__}: {e}"
                log.warning("%s failed (try %d): %s", args, attempt + 1, e)
                await self.drop()
                await asyncio.sleep(1 + attempt)
        self.stats["failed"] += 1
        self.want = None


class Climate:
    def __init__(self):
        self.last = None
        self.errors = 0

    @staticmethod
    def device():
        for d in glob.glob("/sys/bus/iio/devices/iio:device*"):
            try:
                if open(os.path.join(d, "name")).read().strip().startswith("dht11"): return d
            except OSError: pass
        return None

    def read_once(self):
        d = self.device()
        if not d: raise OSError("no dht11 iio device (is dtoverlay=dht11,gpiopin=4 set?)")
        t = int(open(os.path.join(d, "in_temp_input")).read()) / 1000
        h = int(open(os.path.join(d, "in_humidityrelative_input")).read()) / 1000
        if not (-20 <= t <= 60 and 0 <= h <= 100): raise ValueError(f"implausible {t} {h}")
        return t, h

    async def run(self):
        while True:
            for _ in range(5):              # the driver often returns EIO/timeouts; a few tries usually work
                try:
                    t, h = await asyncio.to_thread(self.read_once)
                    self.last = {"temperature_c": round(t, 1), "temperature_f": round(t * 9 / 5 + 32, 1),
                                 "humidity": round(h, 1), "updated": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
                    break
                except Exception as e:
                    self.errors += 1
                    await asyncio.sleep(2.5)  # the sensor needs ~2 s between reads
            await asyncio.sleep(CLIMATE_EVERY_S)


async def handle(reader, writer, strip, climate):
    status, body = 404, {"error": "not found"}
    try:
        head = await asyncio.wait_for(reader.readuntil(b"\r\n\r\n"), 10)
        lines = head.decode("latin-1").split("\r\n")
        method, path = lines[0].split()[:2]
        hdr = {k.strip().lower(): v.strip() for k, v in (l.split(":", 1) for l in lines[1:] if ":" in l)}
        data = await reader.readexactly(int(hdr.get("content-length", 0) or 0))
        if method == "POST" and path == "/govee":
            if not MAC: status, body = 503, {"error": "GOVEE_MAC not set"}
            else:
                try:
                    strip.submit(json.loads(data or b"{}").get("args", ""))
                    status, body = 202, {"queued": True}
                except (ValueError, json.JSONDecodeError) as e:
                    status, body = 400, {"error": str(e)}
        elif method == "GET" and path == "/climate":
            status, body = (200, climate.last) if climate.last else (503, {"error": "no reading yet"})
        elif method == "GET" and path == "/health":
            status, body = 200, {"strip": {**strip.stats, "connected": bool(strip.client and strip.client.is_connected),
                                           "configured": bool(MAC)},
                                 "climate": {"last": climate.last, "readErrors": climate.errors}}
    except Exception as e:
        status, body = 400, {"error": str(e)}
    out = json.dumps(body).encode()
    reason = {200: "OK", 202: "Accepted", 400: "Bad Request", 404: "Not Found", 503: "Service Unavailable"}[status]
    writer.write(f"HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {len(out)}\r\n"
                 f"Connection: close\r\n\r\n".encode() + out)
    try: await writer.drain()
    finally: writer.close()


async def main():
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(message)s")
    strip, climate = Strip(), Climate()
    server = await asyncio.start_server(lambda r, w: handle(r, w, strip, climate), "0.0.0.0", PORT)
    log.info("listening on :%d (strip %s)", PORT, "configured" if MAC else "NOT configured")
    await asyncio.gather(server.serve_forever(), strip.run(), climate.run())


if __name__ == "__main__":
    asyncio.run(main())
