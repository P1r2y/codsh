import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

import install
import store_update


class StoreUpdateTests(unittest.TestCase):
    def setUp(self):
        scratch = tempfile.TemporaryDirectory(prefix='codsh-store-')
        self.addCleanup(scratch.cleanup)
        base = Path(scratch.name)
        self.dest = base/'installation'
        self.source = base/'store-new/app'
        self.source.mkdir(parents=True)
        (self.source/'ChatGPT.exe').touch()
        (self.source.parent/'AppxManifest.xml').write_text(
            '<Package><Applications><Application Id="App" Executable="app/ChatGPT.exe"/></Applications></Package>')
        self.record = {'clientVersion':install.VERSION, 'pluginVersion':install.MANIFEST['version'],
                       'source':str(base/'store-old/app'), 'runtime':str(self.dest/'runtimes/old/app')}
        self.record_file = self.dest/'installation.json'
        install.write_json(self.dest/'plugins/codex-usage/plugin.json', install.MANIFEST)
        install.write_json(self.record_file, self.record)

    def test_update_promotes_once_and_cache_skips_all_archive_io(self):
        runtime = self.dest/'runtimes/new/app'
        runtime.mkdir(parents=True)
        (runtime/'ChatGPT.exe').touch()
        updated = dict(self.record, source=str(self.source), runtime=str(runtime), clientVersion='99.1.1')
        with (patch.object(store_update, 'registered_store_source', return_value=self.source),
              patch.object(store_update, 'validate_client', return_value='99.1.1') as validate,
              patch.object(store_update, 'runtime_record', return_value=(updated, False)) as prepare):
            self.assertEqual(store_update.refresh(self.dest), 'ready')
            self.assertEqual(store_update.read_json(self.record_file), updated)
            self.assertEqual(store_update.refresh(self.dest), 'current')
            validate.assert_called_once_with(self.source/'resources/app.asar', allow_newer=True)
            prepare.assert_called_once()

    def test_incompatibility_is_cached_for_one_package_and_plugin_release(self):
        with (patch.object(store_update, 'registered_store_source', return_value=self.source),
              patch.object(store_update, 'validate_client', side_effect=install.IncompatibleClient('changed')) as validate,
              patch.object(store_update, 'runtime_record') as prepare):
            for _ in range(2): self.assertEqual(store_update.refresh(self.dest), 'incompatible')
            validate.assert_called_once()
            prepare.assert_not_called()
            self.assertEqual(store_update.read_json(self.record_file), self.record)
            cached = self.dest/'update-status.json'
            install.write_json(cached, dict(store_update.read_json(cached), pluginVersion='old'))
            self.assertEqual(store_update.refresh(self.dest), 'incompatible')
            self.assertEqual(validate.call_count, 2)

    def test_package_replaced_during_update_preserves_the_previous_selection(self):
        with (patch.object(store_update, 'registered_store_source', side_effect=[self.source, self.source.parent/'replaced']),
              patch.object(store_update, 'validate_client', return_value='99.1.1'),
              patch.object(store_update, 'runtime_record', return_value=({}, False))):
            self.assertEqual(store_update.refresh(self.dest), 'retry')
        self.assertEqual(store_update.read_json(self.record_file), self.record)

    def test_foreign_entry_point_is_not_promoted(self):
        (self.source.parent/'AppxManifest.xml').write_text('<Package><Applications/></Package>')
        with (patch.object(store_update, 'registered_store_source', return_value=self.source),
              patch.object(store_update, 'validate_client') as validate):
            self.assertEqual(store_update.refresh(self.dest), 'incompatible')
            validate.assert_not_called()
        self.assertEqual(store_update.read_json(self.record_file), self.record)

    def test_concurrent_installer_and_uninstall_skip_background_work(self):
        with patch.object(store_update, 'registered_store_source') as query:
            with install.installation_lock(self.dest):
                self.assertEqual(store_update.refresh(self.dest), 'busy')
            (self.dest/'plugins/codex-usage/plugin.json').unlink()
            self.assertEqual(store_update.refresh(self.dest), 'uninstalled')
            query.assert_not_called()
