"""安装 Codex 本地增强插件和最小加载入口。"""
from __future__ import annotations
import argparse
import copy
import ctypes
from contextlib import contextmanager
import errno
import hashlib
import json
import os
import re
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import time
import uuid
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent
DEFAULT = Path(os.environ['LOCALAPPDATA']) / 'CodexUsageUI'
MANIFEST = json.loads((ROOT/'plugin/plugin.json').read_text(encoding='utf-8'))
VERSION = MANIFEST['clientVersion']
CLIENT_VERSIONS = tuple(MANIFEST.get('clientVersions', [VERSION]))
STORE_PACKAGE = re.compile(r'OpenAI\.Codex_(\d+(?:\.\d+){3})_[^_]+__2p2nqsd0c76g0', re.I)
BRIDGE_MAIN = '.vite/build/early-bootstrap.js'
BRIDGE_PRELOAD = '.vite/build/preload.js'
NATIVE_MARKERS = (
    'data-thread-find-composer', 'data-thread-scroll-footer', 'data-above-composer-conversation-id',
    'data-content-search-turn-key', 'data-response-annotation-conversation', 'turn-action-controls',
    'data-app-navigation-rail', 'data-chatgpt-composer'
)

def read_header(p):
    with p.open('rb') as f:
        h = struct.unpack('<IIII', f.read(16))
        return json.loads(f.read(h[3])), 8 + h[1]

def entry(root, name):
    d = root
    for part in name.split('/'):
        d = d['files'][part]
    return d

def read_entry(archive, header, offset, name):
    d = entry(header, name)
    with archive.open('rb') as f:
        f.seek(offset + int(d['offset']))
        return f.read(d['size'])

def archive_files(directory):
    for name, record in directory.get('files', {}).items():
        if 'files' in record:
            yield from archive_files(record)
        elif name.endswith('.js') and 'offset' in record:
            yield record

def put(root, name, value):
    d = root
    parts = name.split('/')
    for part in parts[:-1]:
        d = d.setdefault('files', {}).setdefault(part, {'files': {}})
    d.setdefault('files', {})[parts[-1]] = value

def integrity(data):
    block = 4 * 1024 * 1024
    return {'algorithm':'SHA256','hash':hashlib.sha256(data).hexdigest(),
            'blockSize':block,'blocks':[hashlib.sha256(data[i:i+block]).hexdigest() for i in range(0,len(data),block)]}

def write_archive(source, target, changes):
    """保留原条目，只在独立输出中添加或更新指定入口。"""
    header, offset = read_header(source)
    next_offset = source.stat().st_size - offset
    new_header = copy.deepcopy(header)
    for name, data in changes.items():
        put(new_header, name, {'size':len(data), 'offset':str(next_offset), 'integrity':integrity(data)})
        next_offset += len(data)
    raw = json.dumps(new_header, ensure_ascii=False, separators=(',', ':')).encode()
    padded = raw + b'\0' * ((-len(raw)) % 4)
    header_pickle = struct.pack('<II', len(padded)+4, len(raw)) + padded
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_suffix('.building')
    with temporary.open('wb') as out, source.open('rb') as inp:
        out.write(struct.pack('<II', 4, len(header_pickle)))
        out.write(header_pickle)
        inp.seek(offset)
        shutil.copyfileobj(inp, out, 1024*1024)
        for data in changes.values(): out.write(data)
    os.replace(temporary, target)


class IncompatibleClient(RuntimeError):
    pass


def version_parts(version):
    return tuple(map(int, version.split('.')))


def validate_client(source, *, allow_newer=False):
    try:
        header, offset = read_header(source)
        package = json.loads(read_entry(source, header, offset, 'package.json'))
    except (KeyError, ValueError, struct.error, TypeError) as err:
        raise IncompatibleClient('客户端 ASAR 或 package.json 结构不匹配') from err
    if not isinstance(package, dict) or not isinstance(package.get('version'), str):
        raise IncompatibleClient('客户端缺少版本号')
    version = package.get('version', '')
    if version not in CLIENT_VERSIONS:
        # 仅已注册的商店原包可用结构检查适配后续版本。
        if not (allow_newer and re.fullmatch(r'\d+\.\d+\.\d+', version)
                and version_parts(version) > version_parts(VERSION)
                and package.get('name') == 'openai-codex-electron'):
            raise IncompatibleClient(f"客户端版本 {version} 未适配；支持 {', '.join(CLIENT_VERSIONS)}")
    try:
        if 'enhancement-loader.cjs' in entry(header, '.vite/build').get('files', {}):
            raise IncompatibleClient('所选客户端已包含加载器；请指定原版 app 目录')
    except KeyError: raise IncompatibleClient('客户端加载入口缺失，已停止安装') from None
    if package.get('main', '').removeprefix('./') != BRIDGE_MAIN:
        raise IncompatibleClient('客户端主入口不匹配，已停止安装')
    for name in [BRIDGE_MAIN, BRIDGE_PRELOAD]:
        try: code = read_entry(source, header, offset, name)
        except KeyError: raise IncompatibleClient(f'加载入口缺失：{name}') from None
        if not re.search(rb"\brequire\s*\(\s*(['\"`])electron\1\s*\)", code):
            raise IncompatibleClient(f'加载入口结构不匹配：{name}')
        if name == BRIDGE_PRELOAD and b'codex_desktop:message-for-view' not in code:
            raise IncompatibleClient('原生额度通知入口不匹配，已停止安装')
    missing = {marker.encode() for marker in NATIVE_MARKERS}
    webview = source.with_name('webview.asar')
    if webview.is_file():
        try:
            assets_header, offset = read_header(webview)
            assets = entry(assets_header, 'webview/assets')
        except (KeyError, ValueError, struct.error, TypeError) as err:
            raise IncompatibleClient('独立原生界面资源结构不匹配，已停止安装') from err
    else:
        webview = source
        try: assets = entry(header, 'webview/assets')
        except KeyError: raise IncompatibleClient('原生界面资源缺失，已停止安装') from None
    with webview.open('rb') as handle:
        for record in archive_files(assets):
            handle.seek(offset + int(record['offset']))
            code = handle.read(record['size'])
            missing.difference_update(marker for marker in tuple(missing) if marker in code)
            if not missing: break
    if missing: raise IncompatibleClient('原生界面结构不匹配：'+', '.join(sorted(marker.decode() for marker in missing)))
    return version


def build_archive(source, target):
    validate_client(source)
    return write_bridge_archive(source, target)


def write_bridge_archive(source, target):
    header, offset = read_header(source)
    early, preload = BRIDGE_MAIN, BRIDGE_PRELOAD
    changes = {
        early: b"require('./enhancement-loader.cjs').register();\n" + read_entry(source, header, offset, early),
        preload: read_entry(source, header, offset, preload) + b'\n;' + (ROOT/'dist/enhancement-preload.cjs').read_bytes(),
        '.vite/build/enhancement-loader.cjs': (ROOT/'src/enhancement-loader.cjs').read_bytes(),
        '.vite/build/protocol.cjs': (ROOT/'src/protocol.cjs').read_bytes()
    }
    write_archive(source, target, changes)
    return {name:hashlib.sha256(data).hexdigest() for name, data in changes.items()}


def choose_source(candidates):
    found = {}
    for candidate in candidates:
        path = Path(candidate).resolve()
        archive = path/'resources/app.asar'
        if not archive.is_file() or not (path/'ChatGPT.exe').is_file(): continue
        if (path/'resources/codsh-loader.json').exists(): continue
        try:
            header, offset = read_header(archive)
            if 'enhancement-loader.cjs' in entry(header, '.vite/build').get('files', {}): continue
            package = json.loads(read_entry(archive, header, offset, 'package.json'))
            if package.get('main', '').removeprefix('./') != BRIDGE_MAIN: continue
            version = tuple(int(part) for part in package['version'].split('.'))
        except (OSError, KeyError, ValueError, struct.error): continue
        found[path] = version
    if not found: raise RuntimeError('未找到 Codex 原客户端；请用 --source 指定 app 目录')
    return max(found, key=lambda path: found[path])


def registered_store_source():
    kernel = ctypes.WinDLL('kernel32')
    uint, string = ctypes.c_uint32, ctypes.c_wchar_p
    query = kernel.GetPackagesByPackageFamily
    query.argtypes = [string, ctypes.POINTER(uint), ctypes.POINTER(string), ctypes.POINTER(uint), string]
    query.restype = ctypes.c_long
    locate = kernel.GetPackagePathByFullName
    locate.argtypes = [string, ctypes.POINTER(uint), string]
    locate.restype = ctypes.c_long
    family = 'OpenAI.Codex_2p2nqsd0c76g0'
    insufficient_buffer = 122
    count, length = uint(), uint()
    rc = query(family, ctypes.byref(count), None, ctypes.byref(length), None)
    if rc == 0 and not count.value: return None
    if rc != insufficient_buffer: raise ctypes.WinError(rc)
    names = (string * count.value)()
    buffer = ctypes.create_unicode_buffer(length.value)
    rc = query(family, ctypes.byref(count), names, ctypes.byref(length), buffer)
    if rc: raise ctypes.WinError(rc)
    # 同一包族也可能登记了语言资源包，只取当前用户的主包。
    candidates = []
    for name in names[:count.value]:
        match = STORE_PACKAGE.fullmatch(name)
        if match: candidates.append((version_parts(match[1]), name))
    if not candidates: return None
    name = max(candidates)[1]
    length = uint()
    rc = locate(name, ctypes.byref(length), None)
    if rc != insufficient_buffer: raise ctypes.WinError(rc)
    buffer = ctypes.create_unicode_buffer(length.value)
    rc = locate(name, ctypes.byref(length), buffer)
    if rc: raise ctypes.WinError(rc)
    return (Path(buffer.value)/'app').resolve()


def validate_store_layout(source):
    manifest = ET.parse(source.parent/'AppxManifest.xml')
    application = manifest.find(".//{*}Applications/{*}Application[@Id='App']")
    executable = '' if application is None else application.get('Executable', '')
    if executable.replace('\\', '/').lower() != 'app/chatgpt.exe' or not (source/'ChatGPT.exe').is_file():
        raise IncompatibleClient('商店客户端启动入口已变更')


def find_source(destination=None):
    try: registered = registered_store_source()
    except OSError: registered = None
    if registered: return registered
    return find_unregistered_source(destination)


def find_unregistered_source(destination):
    candidates = []
    for base in {DEFAULT, destination or DEFAULT}:
        try:
            record = json.loads((base/'installation.json').read_text(encoding='utf-8-sig'))
            candidates.append(record['source'])
        except (OSError, KeyError, ValueError): pass
    applications = Path(os.environ.get('ProgramFiles', r'C:\Program Files'))/'WindowsApps'
    try: candidates.extend(folder/'app' for folder in applications.glob('OpenAI.Codex_*__2p2nqsd0c76g0') if folder.is_dir())
    except OSError: pass
    candidates.append(Path(os.environ['LOCALAPPDATA'])/'Programs/OpenAI/Codex')
    return choose_source(candidates)

def clone_runtime(source, target):
    count = {'linked':0,'copied':0}
    for base, dirs, names in os.walk(source):
        relative = Path(base).relative_to(source)
        dest_dir = target/relative
        dest_dir.mkdir(parents=True,exist_ok=True)
        for name in names:
            rel = relative/name
            if rel == Path('resources/app.asar'): continue
            src, dst = source/rel, target/rel
            if dst.exists(): continue
            try:
                os.link(src,dst);count['linked']+=1
            except OSError:
                shutil.copy2(src,dst);count['copied']+=1
    return count

def asar_header_hash(archive):
    with archive.open('rb') as handle:
        size = struct.unpack('<IIII', handle.read(16))[3]
        return hashlib.sha256(handle.read(size)).hexdigest()


def prepare_portable_executable(executable, archive, original_header_hash=None):
    """为用户目录副本生成匹配的程序集清单与 ASAR 摘要，保留完整性校验。"""
    k = ctypes.WinDLL('kernel32', use_last_error=True)
    pointer = ctypes.c_void_p
    signatures = [
        ('LoadLibraryExW',[ctypes.c_wchar_p,pointer,ctypes.c_uint],pointer),
        ('FindResourceW',[pointer,pointer,pointer],pointer),
        ('SizeofResource',[pointer,pointer],ctypes.c_uint),
        ('LoadResource',[pointer,pointer],pointer),('LockResource',[pointer],pointer),
        ('FreeLibrary',[pointer],ctypes.c_int),
        ('EnumResourceLanguagesW',[pointer,pointer,pointer,pointer,pointer],ctypes.c_int),
        ('BeginUpdateResourceW',[ctypes.c_wchar_p,ctypes.c_int],pointer),
        ('UpdateResourceW',[pointer,pointer,pointer,ctypes.c_ushort,pointer,ctypes.c_uint],ctypes.c_int),
        ('EndUpdateResourceW',[pointer,ctypes.c_int],ctypes.c_int)]
    for name, args, result in signatures:
        fn=getattr(k,name);fn.argtypes=args;fn.restype=result
    h=k.LoadLibraryExW(str(executable),None,2)
    if not h: raise ctypes.WinError(ctypes.get_last_error())
    integrity_type=ctypes.c_wchar_p('INTEGRITY');integrity_name=ctypes.c_wchar_p('ELECTRONASAR')
    def resource(kind,name):
        r=k.FindResourceW(h,name,kind)
        if not r:raise ctypes.WinError(ctypes.get_last_error())
        return ctypes.string_at(k.LockResource(k.LoadResource(h,r)),k.SizeofResource(h,r))
    try:
        manifest=resource(24,1).decode('utf-8')
        manifest=re.sub(r'<dependency><dependentAssembly><assemblyIdentity type="win32" name="\d+\.\d+\.\d+\.\d+"[^>]+/></dependentAssembly></dependency>','',manifest)
        records=json.loads(resource(integrity_type,integrity_name))
        matching=[item for item in records if item['file'].replace('\\','/')=='resources/app.asar']
        if len(matching)!=1 or matching[0].get('alg')!='SHA256':
            raise IncompatibleClient('客户端 ASAR 完整性记录不匹配')
        if original_header_hash and matching[0]['value']!=original_header_hash:
            raise IncompatibleClient('原客户端程序与 ASAR 摘要不匹配')
        hash_value=asar_header_hash(archive)
        matching[0]['value']=hash_value
        languages={}
        for key,kind,name in [('manifest',24,1),('integrity',integrity_type,integrity_name)]:
            values=[]
            @ctypes.WINFUNCTYPE(ctypes.c_int,pointer,pointer,pointer,ctypes.c_ushort,pointer)
            def capture(module, resource_type, resource_name, language, context):
                values.append(language);return 1
            if not k.EnumResourceLanguagesW(h,kind,name,capture,None):raise ctypes.WinError(ctypes.get_last_error())
            languages[key]=values
    finally: k.FreeLibrary(h)
    updates=[(24,1,manifest.encode(),languages['manifest']),
             (integrity_type,integrity_name,json.dumps(records,separators=(',',':')).encode(),languages['integrity'])]
    handle=k.BeginUpdateResourceW(str(executable),False)
    if not handle:raise ctypes.WinError(ctypes.get_last_error())
    try:
        for kind,name,data,langs in updates:
            buf=ctypes.create_string_buffer(data)
            for language in langs:
                if not k.UpdateResourceW(handle,kind,name,language,buf,len(data)):
                    raise ctypes.WinError(ctypes.get_last_error())
    except BaseException:
        k.EndUpdateResourceW(handle,True);raise
    if not k.EndUpdateResourceW(handle,False):raise ctypes.WinError(ctypes.get_last_error())
    return hash_value


def file_hash(file):
    with file.open('rb') as handle:
        return hashlib.file_digest(handle, 'sha256').hexdigest()


def verify_bundles():
    digest = hashlib.sha256()
    files = sorted(p for p in (ROOT/'src').rglob('*') if p.suffix in {'.mjs', '.cjs', '.css'})
    for file in files:
        digest.update(file.relative_to(ROOT).as_posix().encode() + b'\0')
        digest.update(file.read_text(encoding='utf-8').replace('\r\n', '\n').encode() + b'\0')
    expected = b'// codsh-source-sha256:' + digest.hexdigest().encode()
    for name in ['usage-preload.cjs', 'enhancement-preload.cjs']:
        file = ROOT/'dist'/name
        if not file.is_file() or file.read_bytes().splitlines()[0] != expected:
            raise RuntimeError('构建文件缺失或已过期；开发者请运行 npm ci --ignore-scripts 和 npm run build')


def write_atomic(target, data):
    target.parent.mkdir(parents=True, exist_ok=True)
    temporary = target.with_name(f'.{target.name}.{uuid.uuid4().hex}.tmp')
    try:
        temporary.write_bytes(data)
        os.replace(temporary, target)
    finally: temporary.unlink(missing_ok=True)


def write_json(target, data):
    write_atomic(target, json.dumps(data, ensure_ascii=False, indent=2).encode())


@contextmanager
def installation_lock(destination, *, wait=True):
    import msvcrt
    destination.mkdir(parents=True, exist_ok=True)
    with (destination/'.install.lock').open('a+b') as handle:
        deadline = time.monotonic() + 120
        while True:
            handle.seek(0)
            try: msvcrt.locking(handle.fileno(), msvcrt.LK_NBLCK, 1)
            except OSError as err:
                if err.errno not in (errno.EACCES, errno.EDEADLK): raise
                if not wait:
                    yield False
                    return
                if time.monotonic() > deadline: raise TimeoutError('另一项安装仍在运行') from err
                time.sleep(.2)
            else: break
        try: yield True
        finally:
            handle.seek(0)
            msvcrt.locking(handle.fileno(), msvcrt.LK_UNLCK, 1)


def prepare_runtime(source, destination, original_hash, version):
    bridge = hashlib.sha256(original_hash.encode())
    # 商店也会仅更新 Electron 或 DLL，此时应用版本和 ASAR 摘要可同时不变。
    package = source.parent.name
    native_id = package.lower() if STORE_PACKAGE.fullmatch(package) else file_hash(source/'ChatGPT.exe')
    bridge.update(b'\0native-runtime\0' + native_id.encode() + b'\0')
    for file in [ROOT/'src/enhancement-loader.cjs', ROOT/'src/protocol.cjs', ROOT/'dist/enhancement-preload.cjs']:
        data = file.read_bytes().replace(b'\r\n', b'\n')
        # 前端版本摘要不影响桥本身的身份，普通插件升级可复用运行时。
        if file.parent.name == 'dist': data = data.split(b'\n', 1)[1]
        bridge.update(data)
    bridge_hash = bridge.hexdigest()
    runtimes = destination/'runtimes'
    runtime = runtimes/f'{version}-{bridge_hash[:16]}'
    if runtime.exists():
        record_file = runtime/'runtime.json'
        if not record_file.is_file(): raise RuntimeError('运行时目录未登记，拒绝覆盖')
        record = json.loads(record_file.read_text(encoding='utf-8'))
        if record['bridgeSha256'] != bridge_hash or record['originalAsarSha256'] != original_hash:
            raise RuntimeError('运行时身份不符')
        for name, digest in record['files'].items():
            if file_hash(runtime/name) != digest: raise RuntimeError('运行时文件校验不符')
        return runtime/'app', True
    staging = runtimes/('.building-'+uuid.uuid4().hex)
    try:
        app = staging/'app'
        clone_runtime(source, app)
        original = source/'resources/app.asar'
        write_bridge_archive(original, app/'resources/app.asar')
        independent = app/'ChatGPT.portable-building'
        shutil.copy2(source/'ChatGPT.exe', independent)
        os.replace(independent, app/'ChatGPT.exe')
        prepare_portable_executable(app/'ChatGPT.exe', app/'resources/app.asar', asar_header_hash(original))
        write_json(app/'resources/codsh-loader.json', {'base':os.path.relpath(destination, runtime/'app/resources')})
        write_json(staging/'runtime.json', {
            'clientVersion':version, 'bridgeSha256':bridge_hash, 'originalAsarSha256':original_hash,
            'files':{str(p.relative_to(staging)).replace('\\','/'):file_hash(p) for p in [
                app/'ChatGPT.exe', app/'resources/app.asar', app/'resources/codsh-loader.json']}
        })
        staging.rename(runtime)
    except BaseException:
        if staging.exists() and staging.resolve().parent == runtimes.resolve(): shutil.rmtree(staging)
        raise
    return runtime/'app', False


def install_plugin(source, destination):
    plugin = destination/'plugins/codex-usage'
    for file in ['worker-client.cjs', 'usage-worker.cjs', 'usage-model.cjs', 'quota-model.cjs', 'usage-data.cjs', 'project-cache.cjs', 'project-cache-worker.cjs', 'log-watch.cjs', 'rollout-store.cjs', 'protocol.cjs', 'store-update.cjs', 'usage-host.cjs']:
        write_atomic(plugin/'lib'/file, (ROOT/'src'/file).read_bytes())
    (plugin/'lib/agent-speed.cjs').unlink(missing_ok=True)
    # 提交完整前端后再更新清单，加载器按摘要切换版本。
    write_atomic(plugin/'ui/usage-preload.cjs', (ROOT/'dist/usage-preload.cjs').read_bytes())
    write_atomic(plugin/'plugin.json', (ROOT/'plugin/plugin.json').read_bytes())
    for variant in ['lightunplated', 'unplated']:
        icon = source.parent/'assets'/f'Square44x44Logo.targetsize-32_altform-{variant}.png'
        if icon.is_file(): write_atomic(plugin/'assets/app-icons'/icon.name, icon.read_bytes())
    settings = destination/'plugins.json'
    configuration = json.loads(settings.read_text(encoding='utf-8-sig')) if settings.exists() else {}
    configuration['loaderVersion'] = MANIFEST['loaderVersion']
    configuration.setdefault('plugins', {}).setdefault('codex-usage', {'enabled':True})
    write_json(settings, configuration)


def install_controls(destination):
    scripts = {
        'Start-CodexUsageUI.ps1': r'''$ErrorActionPreference='Stop'
$record=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'installation.json') -Raw -Encoding UTF8 | ConvertFrom-Json
$base=[IO.Path]::GetFullPath($PSScriptRoot)+[IO.Path]::DirectorySeparatorChar
$runtime=[IO.Path]::GetFullPath((Join-Path $record.runtime 'ChatGPT.exe'))
if(-not $runtime.StartsWith($base,[StringComparison]::OrdinalIgnoreCase)){throw '运行时路径无效'}
Push-Location -LiteralPath (Split-Path $runtime)
try { & $runtime @args } finally { Pop-Location }
''',
        'Start-OriginalCodex.ps1': r'''$ErrorActionPreference='Stop'
$record=Get-Content -LiteralPath (Join-Path $PSScriptRoot 'installation.json') -Raw -Encoding UTF8 | ConvertFrom-Json
if((Split-Path (Split-Path $record.source) -Leaf) -like 'OpenAI.Codex_*__2p2nqsd0c76g0'){
  & "$env:SystemRoot\explorer.exe" 'shell:AppsFolder\OpenAI.Codex_2p2nqsd0c76g0!App'
}else{ & (Join-Path $record.source 'ChatGPT.exe') @args }
''',
        'Set-UsagePlugin.ps1': r'''param([ValidateSet('Enable','Disable')][string]$Mode='Enable')
$ErrorActionPreference='Stop'
$file=Join-Path $PSScriptRoot 'plugins.json'
$settings=Get-Content -LiteralPath $file -Raw -Encoding UTF8 | ConvertFrom-Json
$settings.plugins.'codex-usage'.enabled=($Mode -eq 'Enable')
$temporary=$file+'.tmp'
[IO.File]::WriteAllText($temporary,($settings | ConvertTo-Json -Depth 8),([Text.UTF8Encoding]::new($false)))
Move-Item -LiteralPath $temporary -Destination $file -Force
if($Mode -eq 'Disable'){
  $pending=Join-Path $PSScriptRoot 'enable-on-next-start.flag'
  if(Test-Path -LiteralPath $pending){Remove-Item -LiteralPath $pending -Force}
}
''',
        'Uninstall-UsagePlugin.ps1': r'''$ErrorActionPreference='Stop'
& (Join-Path $PSScriptRoot 'Set-UsagePlugin.ps1') -Mode Disable
$base=[IO.Path]::GetFullPath($PSScriptRoot)
$expected=Join-Path $base 'plugins\codex-usage'
$target=[IO.Path]::GetFullPath($expected)
if(-not [string]::Equals($target,$expected,[StringComparison]::OrdinalIgnoreCase) -or -not $target.StartsWith($base+[IO.Path]::DirectorySeparatorChar,[StringComparison]::OrdinalIgnoreCase)){throw '插件目录校验失败'}
if(Test-Path -LiteralPath $target){Remove-Item -LiteralPath $target -Recurse -Force}
$integration=Join-Path $base 'shortcut-integration.json'
if(Test-Path -LiteralPath $integration){$original=Get-Content -LiteralPath $integration -Raw -Encoding UTF8 | ConvertFrom-Json; if(Test-Path -LiteralPath $original.backup){Copy-Item -LiteralPath $original.backup -Destination $original.path -Force}}
'''
    }
    for mode in ['Enable', 'Disable']:
        scripts[mode+'-UsagePlugin.ps1'] = "& (Join-Path $PSScriptRoot 'Set-UsagePlugin.ps1') -Mode "+mode+'\n'
    for name, text in scripts.items(): write_atomic(destination/name, text.encode('utf-8-sig'))


def install_updater(destination):
    version = MANIFEST['version']
    updater = destination/'updater'
    # 后台只生成运行时。所需文件随安装落盘，仓库移动、删除后仍然可用。
    for relative in ['install.py', 'store_update.py', 'plugin/plugin.json',
                     'src/enhancement-loader.cjs', 'src/protocol.cjs', 'dist/enhancement-preload.cjs',
                     'scripts/Set-RuntimeShortcut.ps1']:
        write_atomic(updater/version/relative, (ROOT/relative).read_bytes())
    python = Path(sys.executable)
    windowless = python.with_name('pythonw.exe')
    write_json(updater/'command.json', {'version': version, 'python': str(windowless if windowless.exists() else python)})


def runtime_record(source, destination, version):
    original = source/'resources/app.asar'
    before = file_hash(original)
    runtime, reused = prepare_runtime(source, destination, before, version)
    if file_hash(original) != before: raise RuntimeError('原版文件在准备期间发生变化')
    return {'pluginVersion':MANIFEST['version'], 'clientVersion':version, 'source':str(source),
            'destination':str(destination), 'runtime':str(runtime), 'originalAsarSha256':before,
            'createdAt':time.strftime('%Y-%m-%d %H:%M:%S')}, reused


def select_runtime(destination, record):
    if (destination/'shortcut-integration.json').is_file():
        command = ['powershell', '-NoProfile', '-NonInteractive', '-ExecutionPolicy', 'Bypass',
                   '-File', str(ROOT/'scripts/Set-RuntimeShortcut.ps1'), str(destination), record['runtime']]
        # Windows 可能正在使用某个快捷方式。重试时脚本会跳过已经切换的入口。
        for attempt in range(2):
            try:
                subprocess.run(command, check=True, timeout=30, creationflags=subprocess.CREATE_NO_WINDOW)
                break
            except subprocess.CalledProcessError:
                if attempt: raise
                time.sleep(0.5)
    write_json(destination/'installation.json', record)


def build(source, destination, *, allow_newer=False):
    source, destination = source.resolve(), destination.resolve()
    if source == destination or source in destination.parents or destination in source.parents:
        raise RuntimeError('安装目录必须独立于原客户端')
    if destination == ROOT or ROOT in destination.parents or destination in ROOT.parents:
        raise RuntimeError('安装目录必须独立于仓库')
    verify_bundles()
    if allow_newer: validate_store_layout(source)
    actual = validate_client(source/'resources/app.asar', allow_newer=allow_newer)
    with installation_lock(destination):
        print('准备加载运行时……', flush=True)
        record, reused = runtime_record(source, destination, actual)
        install_controls(destination)
        install_updater(destination)
        install_plugin(source, destination)
        select_runtime(destination, record)
    print(f"插件 {record['pluginVersion']} 已安装；运行时{'复用' if reused else '新建'}。", flush=True)
    return record


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--source', type=Path)
    parser.add_argument('--destination', type=Path, default=DEFAULT)
    args = parser.parse_args()
    try: registered = registered_store_source()
    except OSError: registered = None
    source = args.source or registered or find_unregistered_source(args.destination)
    build(source, args.destination, allow_newer=(source.resolve() == registered))
