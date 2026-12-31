"""Pytest 全局配置：测试态轻量化加速 + 彻底止血 FastAPI 缓存与后台资源泄漏。"""
from __future__ import annotations

import copy
import functools
import gc
import os
from pathlib import Path
import sys
import tempfile

# 在任何业务模块导入前启用测试态加速开关（生产环境绝不设置这些环境变量）。
os.environ.setdefault('ACQUISITION_TEST_FAST_SCRYPT', '1')
os.environ.setdefault('ACQUISITION_TEST_SYNC_CREDITS', '1')
os.environ.setdefault('ACQUISITION_TEST_FAST_SQLITE', '1')
os.environ.setdefault('ACQUISITION_TEST_FAST_FFMPEG', '1')
os.environ.setdefault(
    'ACQUISITION_TEST_PACK_CACHE_DIR',
    str(Path(tempfile.gettempdir()) / 'acquisition-pytest-pack-cache'),
)

import pytest


_TOTAL_APPS_DISPOSED = 0
_ROUTE_CACHES_INSTALLED = False


def _install_static_route_caches() -> None:
    """为测试进程内高频重复构建的纯静态 Starlette/FastAPI 元数据安装进程级缓存。

    只缓存与具体 app 实例无关的纯静态路径正则与 Pydantic ModelField（跳过 `<locals>` 局部类型与可调用 default），
    绝不持有闭包函数或 app 引用，避免内存泄漏与用例间状态串味。
    """
    global _ROUTE_CACHES_INSTALLED
    if _ROUTE_CACHES_INSTALLED:
        return
    _ROUTE_CACHES_INSTALLED = True

    try:
        import starlette.routing as sr
        import fastapi.routing as fr
        import fastapi.dependencies.utils as fdu
        import fastapi.utils as fu
    except Exception:
        return

    cached_compile_path = functools.lru_cache(maxsize=2048)(sr.compile_path)
    sr.compile_path = cached_compile_path
    fr.compile_path = cached_compile_path

    orig_create_model_field = fu.create_model_field
    cmf_cache: dict = {}

    def _is_local_type(tp) -> bool:
        qual = getattr(tp, '__qualname__', '')
        if isinstance(qual, str) and '<locals>' in qual:
            return True
        args = getattr(tp, '__args__', None)
        if args:
            return any(_is_local_type(a) for a in args)
        return False

    def _fast_create_model_field(
        name,
        type_,
        default=fu.Undefined,
        field_info=None,
        alias=None,
        mode='validation',
        **kwargs,
    ):
        if callable(default) or _is_local_type(type_):
            return orig_create_model_field(
                name=name,
                type_=type_,
                default=default,
                field_info=field_info,
                alias=alias,
                mode=mode,
                **kwargs,
            )
        try:
            fi_key = None if field_info is None else (
                type(field_info),
                repr(field_info),
                tuple(field_info.metadata) if getattr(field_info, 'metadata', None) else (),
            )
            key = (name, type_, default, fi_key, alias, mode, tuple(sorted(kwargs.items())))
            hit = cmf_cache.get(key)
            if hit is not None:
                return copy.copy(hit)
            result = orig_create_model_field(
                name=name,
                type_=type_,
                default=default,
                field_info=field_info,
                alias=alias,
                mode=mode,
                **kwargs,
            )
            if len(cmf_cache) < 4096:
                cmf_cache[key] = result
            return copy.copy(result)
        except TypeError:
            return orig_create_model_field(
                name=name,
                type_=type_,
                default=default,
                field_info=field_info,
                alias=alias,
                mode=mode,
                **kwargs,
            )

    fu.create_model_field = _fast_create_model_field
    fdu.create_model_field = _fast_create_model_field
    fr.create_model_field = _fast_create_model_field


_install_static_route_caches()


def _clear_fastapi_callable_caches() -> None:
    """清理 FastAPI 0.165+ 全局 lru_cache，防止闭包路由 handler 钉死整棵 FastAPI app 对象图。"""
    try:
        import fastapi.dependencies.models as fdm
    except Exception:
        return
    for name in (
        '_is_gen_callable_cached',
        '_is_async_gen_callable_cached',
        '_is_coroutine_callable_cached',
    ):
        fn = getattr(fdm, name, None)
        clear = getattr(fn, 'cache_clear', None)
        if callable(clear):
            clear()


def _dispose_app(app) -> None:
    state = getattr(app, 'state', None)
    if state is None:
        return
    prep_threads = getattr(state, '_media_tree_prep_threads', None)
    if isinstance(prep_threads, list):
        for th in list(prep_threads):
            try:
                if th.is_alive():
                    th.join(timeout=5.0)
            except Exception:
                pass
        prep_threads.clear()
    credits_svc = getattr(state, 'credits', None)
    if credits_svc is not None:
        try:
            credits_svc.stop()
        except Exception:
            pass
    for attr in ('credits_engine', 'engine'):
        eng = getattr(state, attr, None)
        if eng is not None:
            try:
                eng.dispose()
            except Exception:
                pass


def _reset_default_credits_service() -> None:
    for mod_name in ('backend.app.credits.ai_gateway', 'app.credits.ai_gateway'):
        mod = sys.modules.get(mod_name)
        if mod is not None:
            setter = getattr(mod, 'set_default_credits_service', None)
            if callable(setter):
                try:
                    setter(None)
                except Exception:
                    pass


def _pop_tracked_apps() -> list:
    refs = []
    for mod_name in ('backend.app.main', 'app.main'):
        mod = sys.modules.get(mod_name)
        tracked = getattr(mod, '_CREATED_APPS_FOR_TEST', None) if mod is not None else None
        if isinstance(tracked, list) and tracked:
            refs.extend(tracked)
            tracked.clear()
    return refs


@pytest.fixture(autouse=True)
def _cleanup_created_apps_and_caches():
    global _TOTAL_APPS_DISPOSED
    yield
    refs = _pop_tracked_apps()
    if not refs:
        return
    for ref in refs:
        app = ref()
        if app is not None:
            _dispose_app(app)
    _TOTAL_APPS_DISPOSED += len(refs)
    _reset_default_credits_service()
    _clear_fastapi_callable_caches()
    # 每累计清理 4 个 app 主动触发一次完整 GC，避免短时闭环对象堆积拉慢后续用例。
    if _TOTAL_APPS_DISPOSED % 4 == 0:
        gc.collect()
