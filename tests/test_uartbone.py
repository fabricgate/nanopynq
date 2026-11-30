import pytest

from nanopynq.errors import TransportTimeout
from nanopynq.transport.uartbone import UARTBone
from tests.fakes import FakeUARTBoneDevice


def test_read_single_word_frames_and_decodes():
    dev = FakeUARTBoneDevice({0x1000 // 4: 0x12345678})
    ub = UARTBone(dev, baudrate=115200)
    assert ub.read(0x1000) == 0x12345678
    assert dev.received[:6] == bytes([0x02, 1, 0x00, 0x00, 0x04, 0x00])


def test_write_incr_burst_big_endian():
    dev = FakeUARTBoneDevice()
    UARTBone(dev, 115200).write(0x2000, [1, 2])
    assert dev.received == bytes([0x01, 2, 0, 0, 0x08, 0x00, 0, 0, 0, 1, 0, 0, 0, 2])
    assert dev.regs[0x2000 // 4] == 1 and dev.regs[0x2004 // 4] == 2


def test_fixed_burst_does_not_advance_address():
    dev = FakeUARTBoneDevice({0: 7})
    assert UARTBone(dev, 115200).read(0, 3, burst="fixed") == [7, 7, 7]


def test_max_write_burst_length_matches_litex_formula():
    assert UARTBone.max_write_burst_length(115200) == 142
    assert UARTBone.max_write_burst_length(9600) == 10
    assert UARTBone.max_write_burst_length(3_000_000) == 255


def test_long_write_is_split_into_frames():
    dev = FakeUARTBoneDevice()
    UARTBone(dev, 9600).write(0, list(range(25)))
    assert dev.frames == 3  # 10 + 10 + 5


def test_read_longer_than_255_is_split():
    dev = FakeUARTBoneDevice({i: i for i in range(300)})
    assert UARTBone(dev, 115200).read(0, 300) == list(range(300))


def test_unaligned_address_raises():
    with pytest.raises(ValueError):
        UARTBone(FakeUARTBoneDevice(), 115200).read(0x1002)


def test_truncated_response_raises_timeout_with_counts():  # Review Focus 2
    dev = FakeUARTBoneDevice({0: 1}, truncate_after=2)
    with pytest.raises(TransportTimeout) as e:
        UARTBone(dev, 115200).read(0, 1)
    assert (e.value.expected, e.value.received) == (4, 2)


def test_max_read_burst_length_keeps_a_read_within_the_bridge_timeout():
    # the 100 ms timer runs from the cmd byte to the last reply byte: 6 + 4k bytes of 10 bits, kept within half
    for baud in (9600, 57600, 115200, 1_000_000, 3_000_000):
        k = UARTBone.max_read_burst_length(baud)
        assert 1 <= k <= 255 and (6 + 4 * k) * 10 / baud <= 0.05


@pytest.mark.parametrize("burst,step", [("incr", 1), ("fixed", 0)])
def test_long_read_is_split_by_baudrate(burst, step):
    dev = FakeUARTBoneDevice({i: i for i in range(64)})
    assert UARTBone(dev, 9600).read(0x40, 25, burst=burst) == [16 + step * i for i in range(25)]
    frames = [dev.received[i : i + 6] for i in range(0, len(dev.received), 6)]
    assert [f[1] for f in frames] == [10, 10, 5]
    assert [int.from_bytes(f[2:], "big") for f in frames] == [16, 16 + 10 * step, 16 + 20 * step]


def test_255_word_read_at_115200_is_split_under_the_100ms_timeout():
    dev = FakeUARTBoneDevice()
    UARTBone(dev, 115200).read(0, 255)
    assert dev.frames == 2 and dev.received[1::6] == bytes([142, 113])


@pytest.mark.parametrize("addr,length", [(1 << 32, None), (-4, None), ((1 << 32) - 4, 2)])
def test_address_out_of_range_rejected_before_any_byte(addr, length):
    dev = FakeUARTBoneDevice()
    ub = UARTBone(dev, 115200)
    with pytest.raises(ValueError, match="range"):
        ub.read(addr, length)
    with pytest.raises(ValueError, match="range"):
        ub.write(addr, [1] * (length or 1))
    assert dev.received == b""


def test_top_word_address_is_accepted():
    dev = FakeUARTBoneDevice({0x3FFF_FFFF: 9})
    ub = UARTBone(dev, 115200)
    assert ub.read((1 << 32) - 4) == 9
    assert ub.read((1 << 32) - 4, 3, burst="fixed") == [9, 9, 9]
    ub.write((1 << 32) - 4, [1, 2], burst="fixed")
    assert dev.regs[0x3FFF_FFFF] == 2


def test_zero_length_read_reports_length():
    with pytest.raises(ValueError, match="length"):
        UARTBone(FakeUARTBoneDevice(), 115200).read(0, 0)


def test_empty_write_is_a_no_op():
    dev = FakeUARTBoneDevice()
    UARTBone(dev, 115200).write(0x1000, [])
    assert dev.received == b""
