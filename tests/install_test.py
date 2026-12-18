import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import install


class InstallerTests(unittest.TestCase):
    def entries(self, version=None):
        return {
            'package.json':json.dumps({'name':'openai-codex-electron', 'version':version or install.VERSION,
                                       'main':install.BRIDGE_MAIN}).encode(),
            install.BRIDGE_MAIN:b'require("electron");originalMain();',
            install.BRIDGE_PRELOAD:b'require("electron");originalPreload("codex_desktop:message-for-view");',
            'webview/assets/thread.js':('originalReact();'+','.join(install.NATIVE_MARKERS)).encode()
        }

    def archive(self, file, entries):
        header, data = {}, b''
        for name, content in entries.items():
            install.put(header, name, {'size':len(content), 'offset':str(len(data)), 'integrity':install.integrity(content)})
            data += content
        raw = json.dumps(header).encode()
        padded = raw + b'\0' * ((-len(raw)) % 4)
        pickle = struct.pack('<II', len(padded)+4, len(raw)) + padded
        file.write_bytes(struct.pack('<II', 4, len(pickle)) + pickle + data)

    def test_bridge_preserves_native_renderer_and_original(self):
        with tempfile.TemporaryDirectory(prefix='codsh-archive-') as folder:
            source, output = Path(folder)/'original.asar', Path(folder)/'output.asar'
            entries = self.entries()
            self.archive(source, entries)
            original = source.read_bytes()
            changed = install.build_archive(source, output)
            self.assertEqual(set(changed), {'.vite/build/early-bootstrap.js', '.vite/build/preload.js',
                '.vite/build/enhancement-loader.cjs', '.vite/build/protocol.cjs'})
            header, offset = install.read_header(output)
            self.assertEqual(install.read_entry(output, header, offset, 'webview/assets/thread.js'), entries['webview/assets/thread.js'])
            old_header, _ = install.read_header(source)
            self.assertEqual(install.entry(header, 'webview/assets/thread.js'), install.entry(old_header, 'webview/assets/thread.js'))
            self.assertEqual(source.read_bytes(), original)

    def test_unsupported_client_stops_before_writing(self):
        with tempfile.TemporaryDirectory(prefix='codsh-version-') as folder:
            source, output = Path(folder)/'original.asar', Path(folder)/'output.asar'
            self.archive(source, {'package.json':b'{"version":"0.0.0"}'})
            with self.assertRaisesRegex(RuntimeError, '未适配'): install.build_archive(source, output)
            self.assertFalse(output.exists())

    def test_prebuilt_bundle_matches_sources(self):
        install.verify_bundles()

    def test_future_store_release_must_still_match_the_native_contract(self):
        with tempfile.TemporaryDirectory(prefix='codsh-future-') as folder:
            archive = Path(folder)/'app.asar'
            entries = self.entries('99.1.1')
            self.archive(archive, entries)
            self.assertEqual(install.validate_client(archive, allow_newer=True), '99.1.1')
            entries['webview/assets/thread.js'] = b'newDOM();'
            self.archive(archive, entries)
            with self.assertRaisesRegex(install.IncompatibleClient, '原生界面结构'):
                install.validate_client(archive, allow_newer=True)

    def test_native_only_store_update_builds_a_new_runtime_with_the_same_asar(self):
        with tempfile.TemporaryDirectory(prefix='codsh-native-') as folder:
            base = Path(folder)
            runtimes = []
            for revision in (1, 2):
                source = base/f'OpenAI.Codex_1.0.0.{revision}_x64__2p2nqsd0c76g0'/'app'
                (source/'resources').mkdir(parents=True)
                (source/'ChatGPT.exe').write_bytes(b'fixture executable')
                (source/'native.dll').write_bytes(bytes([revision]))
                original = source/'resources/app.asar'
                self.archive(original, self.entries())
                with patch.object(install, 'prepare_portable_executable'):
                    runtime, reused = install.prepare_runtime(source, base/'dest', install.file_hash(original), install.VERSION)
                self.assertFalse(reused)
                self.assertEqual((runtime/'native.dll').read_bytes(), bytes([revision]))
                runtimes.append(runtime)
            self.assertNotEqual(*runtimes)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows launcher')
    def test_shortcut_retry_only_publishes_a_successful_selection(self):
        with tempfile.TemporaryDirectory(prefix='codsh-retry-') as folder:
            base = Path(folder)
            (base/'shortcut-integration.json').write_text('{}')
            selection = base/'installation.json'
            install.write_json(selection, {'runtime':'previous'})
            updated = {'runtime':'updated'}
            failure = subprocess.CalledProcessError(1, 'powershell')
            with patch.object(install.time, 'sleep'), patch.object(install.subprocess, 'run', side_effect=failure) as apply:
                with self.assertRaises(subprocess.CalledProcessError):
                    install.select_runtime(base, updated)
                self.assertEqual(apply.call_count, 2)
                self.assertEqual(json.loads(selection.read_text()), {'runtime':'previous'})
            with patch.object(install.time, 'sleep'), patch.object(install.subprocess, 'run', side_effect=[failure, None]):
                install.select_runtime(base, updated)
            self.assertEqual(json.loads(selection.read_text()), updated)

    def test_native_markers_in_nested_assets_are_checked(self):
        with tempfile.TemporaryDirectory(prefix='codsh-nested-') as folder:
            archive = Path(folder)/'app.asar'
            entries = self.entries()
            entries['webview/assets/async/thread.js'] = entries.pop('webview/assets/thread.js')
            self.archive(archive, entries)
            self.assertEqual(install.validate_client(archive), install.VERSION)

    def test_separate_webview_archive_is_validated_and_preserved(self):
        with tempfile.TemporaryDirectory(prefix='codsh-webview-') as folder:
            base = Path(folder)
            source, output = base/'app.asar', base/'enhanced.asar'
            entries = self.entries()
            ui = {'webview/assets/thread.js':entries.pop('webview/assets/thread.js')}
            self.archive(source, entries)
            with self.assertRaisesRegex(install.IncompatibleClient, '原生界面资源缺失'):
                install.validate_client(source)
            webview = base/'webview.asar'
            self.archive(webview, ui)
            before = webview.read_bytes()
            self.assertEqual(install.validate_client(source), install.VERSION)
            install.build_archive(source, output)
            self.assertEqual(webview.read_bytes(), before)
            # 独立归档存在时必须检查实际界面，旧归档中的标记不能掩盖不兼容。
            self.archive(source, self.entries())
            self.archive(webview, {'webview/assets/thread.js':b'changedDOM();'})
            with self.assertRaisesRegex(install.IncompatibleClient, '原生界面结构不匹配'):
                install.validate_client(source)
            webview.write_bytes(b'invalid')
            with self.assertRaisesRegex(install.IncompatibleClient, '独立原生界面资源结构不匹配'):
                install.validate_client(source)

    def test_each_declared_version_and_native_structure(self):
        with tempfile.TemporaryDirectory(prefix='codsh-compat-') as folder:
            archive = Path(folder)/'app.asar'
            for version in install.CLIENT_VERSIONS:
                self.archive(archive, self.entries(version))
                self.assertEqual(install.validate_client(archive), version)
            broken = self.entries()
            broken['webview/assets/thread.js'] = b'changedNativeUI();'
            self.archive(archive, broken)
            with self.assertRaisesRegex(RuntimeError, '原生界面结构不匹配'): install.validate_client(archive)
            broken = self.entries()
            broken['webview/assets/thread.js'] = broken['webview/assets/thread.js'].replace(b'data-chatgpt-composer', b'changed-composer-mode')
            self.archive(archive, broken)
            with self.assertRaisesRegex(RuntimeError, '原生界面结构不匹配'): install.validate_client(archive)
            broken = self.entries()
            broken[install.BRIDGE_PRELOAD] = b'changedPreload();'
            self.archive(archive, broken)
            with self.assertRaisesRegex(RuntimeError, '加载入口结构不匹配'): install.validate_client(archive)
            broken[install.BRIDGE_PRELOAD] = b'require("electron");changedNativeChannel();'
            self.archive(archive, broken)
            with self.assertRaisesRegex(RuntimeError, '原生额度通知入口不匹配'): install.validate_client(archive)

    def test_source_selection_uses_latest_original_without_downgrading(self):
        with tempfile.TemporaryDirectory(prefix='codsh-sources-') as folder:
            candidates = []
            for version in [*install.CLIENT_VERSIONS, '99.1.1']:
                app = Path(folder)/version/'app'
                (app/'resources').mkdir(parents=True)
                (app/'ChatGPT.exe').write_bytes(b'test')
                self.archive(app/'resources/app.asar', self.entries(version))
                candidates.append(app.resolve())
            self.assertEqual(install.choose_source(candidates), candidates[-1])
            with self.assertRaisesRegex(RuntimeError, '未适配'): install.validate_client(candidates[-1]/'resources/app.asar')
            (candidates[-1]/'resources/codsh-loader.json').write_text('{}')
            self.assertEqual(install.choose_source(candidates), candidates[-2])
            # 旧加载器没有外置配置，也不能当作原版再次叠加入口。
            self.archive(candidates[-2]/'resources/app.asar', {**self.entries(), '.vite/build/enhancement-loader.cjs':b'loader();'})
            self.assertEqual(install.choose_source(candidates), candidates[-3])
            with self.assertRaisesRegex(RuntimeError, '已包含加载器'): install.validate_client(candidates[-2]/'resources/app.asar')

    def test_install_preserves_plugin_switch_and_other_plugins(self):
        with tempfile.TemporaryDirectory(prefix='codsh-settings-') as folder:
            destination = Path(folder)
            settings = destination/'plugins.json'
            original = {'loaderVersion':1, 'plugins':{'codex-usage':{'enabled':False}, 'other':{'enabled':True}}, 'extra':7}
            settings.write_text(json.dumps(original))
            obsolete = destination/'plugins/codex-usage/lib/agent-speed.cjs'
            obsolete.parent.mkdir(parents=True)
            obsolete.write_text('previous release')
            # 写入真实构建与源码；这里只隔离图标来源，不启动客户端。
            install.install_plugin(destination/'source/app', destination)
            actual = json.loads(settings.read_text())
            self.assertEqual(actual['loaderVersion'], install.MANIFEST['loaderVersion'])
            self.assertEqual(actual['plugins'], original['plugins'])
            self.assertEqual(actual['extra'], 7)
            self.assertEqual((destination/'plugins/codex-usage/lib/project-cache.cjs').read_bytes(),
                             (install.ROOT/'src/project-cache.cjs').read_bytes())
            self.assertFalse(obsolete.exists())
            for name in ['project-cache-worker.cjs', 'log-watch.cjs', 'usage-worker.cjs', 'worker-client.cjs']:
                self.assertEqual((destination/'plugins/codex-usage/lib'/name).read_bytes(),
                                 (install.ROOT/'src'/name).read_bytes())

    @unittest.skipUnless(sys.platform == 'win32', 'Windows launcher')
    def test_managed_shortcut_goes_direct_and_respects_a_user_retarget(self):
        with tempfile.TemporaryDirectory(prefix='codsh shortcut ') as folder:
            base = Path(folder).resolve()
            runtime = base/'runtimes/current/app'
            runtime.mkdir(parents=True)
            (runtime/'ChatGPT.exe').touch()
            link, backup = base/'Codex.lnk', base/'original.lnk'
            install.write_json(base/'shortcut-integration.json', {'path':str(link), 'backup':str(backup)})
            environment = dict(os.environ, CODSH_TEST_DIR=str(base), CODSH_TEST_RUNTIME=str(runtime),
                               CODSH_TEST_SHORTCUT_SCRIPT=str(install.ROOT/'scripts/Set-RuntimeShortcut.ps1'))
            script = r'''
$ErrorActionPreference='Stop'
$base=$env:CODSH_TEST_DIR
$runtime=$env:CODSH_TEST_RUNTIME
$path=Join-Path $base 'Codex.lnk'
$shell=New-Object -ComObject WScript.Shell
$link=$shell.CreateShortcut($path)
$link.TargetPath=(Get-Command powershell.exe).Source
$link.Arguments='-NoProfile -File "'+(Join-Path $base 'Start-CodexUsageUI.ps1')+'"'
$link.WindowStyle=7
$link.IconLocation="$env:SystemRoot\system32\shell32.dll,1"
$link.Description='Codex'
$link.Save()
$backup=Join-Path $base 'original.lnk'
Copy-Item -LiteralPath $path -Destination $backup
$originalBytes=[Convert]::ToBase64String([IO.File]::ReadAllBytes($backup))
& $env:CODSH_TEST_SHORTCUT_SCRIPT $base $runtime
$link=$shell.CreateShortcut($path)
if($link.TargetPath -ne (Join-Path $runtime 'ChatGPT.exe') -or $link.Arguments -or
   $link.WindowStyle -ne 1 -or $link.WorkingDirectory -ne $runtime -or $link.Description -ne 'Codex' -or
   $link.IconLocation -notlike '*shell32.dll,1'){throw 'Shortcut migration failed'}
$other=Join-Path $base 'runtimes/next/app'
New-Item -ItemType Directory -Path $other -Force | Out-Null
New-Item -ItemType File -Path (Join-Path $other 'ChatGPT.exe') | Out-Null
$link.Arguments='--user-argument'
$link.Save()
& $env:CODSH_TEST_SHORTCUT_SCRIPT $base $other
$link=$shell.CreateShortcut($path)
if($link.TargetPath -ne (Join-Path $other 'ChatGPT.exe') -or $link.Arguments -ne '--user-argument'){throw 'Version switch failed'}
$custom=(Get-Command cmd.exe).Source
$link.TargetPath=$custom
$link.Save()
& $env:CODSH_TEST_SHORTCUT_SCRIPT $base $runtime
if($shell.CreateShortcut($path).TargetPath -ne $custom){throw 'Custom target overwritten'}
if([Convert]::ToBase64String([IO.File]::ReadAllBytes($backup)) -cne $originalBytes){throw 'Backup overwritten'}
'''
            subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script],
                           env=environment, check=True)

    @unittest.skipUnless(sys.platform == 'win32', 'Windows launcher')
    def test_script_launch_forwards_arguments_and_explicit_disable_cancels_pending(self):
        with tempfile.TemporaryDirectory(prefix='codsh-launch-') as folder:
            destination = Path(folder)
            install.install_controls(destination)
            settings = destination/'plugins.json'
            settings.write_text(json.dumps({'plugins':{'codex-usage':{'enabled':False}}}), encoding='utf-8')
            runtime = destination/'runtime with spaces/app'
            runtime.mkdir(parents=True)
            shutil.copy2(Path(os.environ['SystemRoot'])/'System32/cmd.exe', runtime/'ChatGPT.exe')
            install.write_json(destination/'installation.json', {'runtime':str(runtime)})
            pending = destination/'enable-on-next-start.flag'
            pending.write_text('', encoding='utf-8')
            environment = dict(os.environ, CODSH_TEST_DIR=str(destination))
            script = r"& (Join-Path $env:CODSH_TEST_DIR 'Start-CodexUsageUI.ps1') /d /c 'echo %CD%'"
            launched = subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-Command', script],
                                      env=environment, check=True, capture_output=True)
            self.assertEqual(Path(os.fsdecode(launched.stdout.strip())).resolve(), runtime.resolve())
            self.assertTrue(pending.exists())  # consumed by the plugin's loader on a real launch
            subprocess.run(['powershell', '-NoProfile', '-ExecutionPolicy', 'Bypass', '-File',
                            str(destination/'Disable-UsagePlugin.ps1')], check=True, capture_output=True)
            self.assertFalse(json.loads(settings.read_text(encoding='utf-8'))['plugins']['codex-usage']['enabled'])
            self.assertFalse(pending.exists())


if __name__ == '__main__': unittest.main()
