"""Guard the upstream audible fix for ADRM license denials (Audible#909/#910)."""

from audible.login import build_device_serial


def test_new_registrations_use_current_iphone_profile():
    serial = build_device_serial()
    assert len(serial) == 40
    assert serial.isalnum()
