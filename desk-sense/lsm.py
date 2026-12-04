"""LSM9DS1 accelerometer (Sense HAT, I2C 0x6a) read through its FIFO at 476 Hz. Stdlib + python3-smbus."""
import smbus, time
ADDR = 0x6A
CTRL_REG1_G, CTRL_REG6_XL, CTRL_REG8, CTRL_REG9, FIFO_CTRL, FIFO_SRC, OUT_X_XL = 0x10, 0x20, 0x22, 0x23, 0x2E, 0x2F, 0x28
SCALE = 0.122e-3   # g per LSB at +/-4 g


class Accel:
    def __init__(self, bus=1):
        self.b = smbus.SMBus(bus)
        w = self.b.write_byte_data
        w(ADDR, CTRL_REG8, 0x44)            # BDU + auto-increment
        w(ADDR, CTRL_REG1_G, 0x00)          # gyro off, so the FIFO holds accel samples only
        w(ADDR, CTRL_REG6_XL, 0xB0)         # ODR 476 Hz, +/-4 g, bandwidth from ODR
        w(ADDR, FIFO_CTRL, 0x00)            # reset FIFO (bypass)
        w(ADDR, CTRL_REG9, 0x02)            # FIFO enable
        w(ADDR, FIFO_CTRL, 0xC0)            # continuous mode
        time.sleep(0.05)

    def read(self):
        """All samples waiting in the FIFO, as (x, y, z) in g."""
        n = self.b.read_byte_data(ADDR, FIFO_SRC) & 0x3F
        out = []
        while n > 0:
            k = min(n, 5)
            d = self.b.read_i2c_block_data(ADDR, OUT_X_XL, 6 * k)
            for i in range(k):
                v = [int.from_bytes(d[6*i+j:6*i+j+2], "little", signed=True) * SCALE for j in (0, 2, 4)]
                out.append(v)
            n -= k
        return out
