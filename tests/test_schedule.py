# -*- coding: utf-8 -*-
"""Расписание паузы — чистые границы и ночное окно."""
from datetime import time

import schedule


def test_empty_schedule_keeps_current_state():
    assert schedule.schedule_state("", "", time(12, 0)) == "keep"
    assert schedule.schedule_state(None, None, time(3, 0)) == "keep"


def test_overnight_window():
    on, off = "07:00", "23:30"
    assert schedule.schedule_state(on, off, time(23, 30)) == "off"
    assert schedule.schedule_state(on, off, time(23, 59)) == "off"
    assert schedule.schedule_state(on, off, time(0, 0)) == "off"
    assert schedule.schedule_state(on, off, time(6, 59)) == "off"
    assert schedule.schedule_state(on, off, time(7, 0)) == "on"
    assert schedule.schedule_state(on, off, time(12, 0)) == "on"
    assert schedule.schedule_state(on, off, time(23, 29)) == "on"


def test_same_day_window():
    on, off = "14:00", "13:00"
    assert schedule.schedule_state(on, off, time(12, 59)) == "on"
    assert schedule.schedule_state(on, off, time(13, 0)) == "off"
    assert schedule.schedule_state(on, off, time(13, 59)) == "off"
    assert schedule.schedule_state(on, off, time(14, 0)) == "on"


def test_only_one_edge():
    assert schedule.schedule_state("", "22:00", time(21, 59)) == "keep"
    assert schedule.schedule_state("", "22:00", time(22, 0)) == "off"
    assert schedule.schedule_state("07:00", "", time(6, 59)) == "keep"
    assert schedule.schedule_state("07:00", "", time(7, 0)) == "on"


def test_invalid_times_are_ignored():
    assert schedule.schedule_state("nope", "", time(12, 0)) == "keep"
    assert schedule.schedule_state("", "25:00", time(12, 0)) == "keep"
    assert schedule.schedule_state("7", "", time(12, 0)) == "keep"
