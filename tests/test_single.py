"""Один экземпляр GUI: мьютекс Windows виден только в своей сессии."""

import os
import uuid

import single


def _name() -> str:
    return f"Local\\AmbilightTest-{os.getpid()}-{uuid.uuid4().hex[:8]}"


def test_default_mutex_is_not_the_engine_one():
    assert single.MUTEX_NAME == "Local\\AmbilightApp"
    assert single.MUTEX_NAME != "Local\\AmbilightAmbient"


def test_single_instance_blocks_second():
    name = _name()
    first = single.acquire(name)
    assert first is not None
    try:
        assert single.acquire(name) is None
    finally:
        single.release(first)

    # после освобождения имя снова свободно
    again = single.acquire(name)
    assert again is not None
    single.release(again)


def test_release_none_is_safe():
    single.release(None)


def test_release_frees_the_name():
    name = _name()
    handle = single.acquire(name)
    single.release(handle)
    handle = single.acquire(name)
    assert handle is not None
    single.release(handle)
