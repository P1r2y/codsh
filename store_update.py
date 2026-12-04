"""窗口打开后核对注册的商店包，兼容时准备下一次启动。"""
import argparse
import ctypes
import json
from pathlib import Path
import subprocess
import time
from xml.etree.ElementTree import ParseError

from install import (IncompatibleClient, MANIFEST, installation_lock, registered_store_source,
                     runtime_record, select_runtime, validate_client, validate_store_layout, version_parts, write_json)


def read_json(path):
    return json.loads(path.read_text(encoding='utf-8-sig'))


def refresh(destination):
    destination = destination.resolve()
    plugin = destination/'plugins/codex-usage/plugin.json'
    if not plugin.is_file(): return 'uninstalled'
    with installation_lock(destination, wait=False) as acquired:
        if not acquired: return 'busy'
        if not plugin.is_file(): return 'uninstalled'
        record = read_json(destination/'installation.json')
        release = MANIFEST['version']
        if record['pluginVersion'] != release or read_json(plugin)['version'] != release: return 'superseded'

        status_file = destination/'update-status.json'
        identity = {'pluginVersion': release}
        def status(state, **details):
            write_json(status_file, {**identity, 'state': state, 'time': int(time.time()), **details})
            return state

        try:
            source = registered_store_source()
            if not source: return 'no-store'
            identity['package'] = source.parent.name
            previous = read_json(status_file) if status_file.is_file() else {}
            same_package = all(previous.get(key) == value for key, value in identity.items())
            # 商店包的完整标识随版本变化。相同标识不再打开或散列 ASAR。
            if Path(record['source']) == source and (Path(record['runtime'])/'ChatGPT.exe').is_file():
                if same_package and previous.get('state') in ('current', 'ready'): return 'current'
                return status('current', clientVersion=record['clientVersion'])
            if same_package:
                if previous.get('state') in ('incompatible', 'older'): return previous['state']
                if previous.get('state') == 'retry' and time.time() - previous.get('time', 0) < 600:
                    return 'retry'
            validate_store_layout(source)
            version = validate_client(source/'resources/app.asar', allow_newer=True)
            if version_parts(version) < version_parts(record['clientVersion']):
                return status('older', clientVersion=version)
            updated, _ = runtime_record(source, destination, version)
            if registered_store_source() != source: return status('retry', reason='准备期间商店安装包发生变化')
            if not plugin.is_file(): return 'uninstalled'
            select_runtime(destination, updated)
            return status('ready', clientVersion=version)
        except IncompatibleClient as err:
            return status('incompatible', reason=str(err))
        except (OSError, ValueError, KeyError, ParseError, RuntimeError, subprocess.SubprocessError) as err:
            return status('retry', reason=str(err))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('destination', type=Path)
    # PROCESS_MODE_BACKGROUND_BEGIN lowers scheduling priority for this helper's disk I/O and CPU.
    kernel = ctypes.WinDLL('kernel32')
    kernel.GetCurrentProcess.restype = ctypes.c_void_p
    kernel.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    kernel.SetPriorityClass(kernel.GetCurrentProcess(), 0x00100000)
    result = refresh(parser.parse_args().destination)
    raise SystemExit(1 if result in ('incompatible', 'retry') else 0)
