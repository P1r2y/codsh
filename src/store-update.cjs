'use strict';
const fs = require('node:fs/promises');
const path = require('node:path');
const {spawn} = require('node:child_process');

async function checkStore(base) {
  const directory = path.join(base, 'updater');
  const {python, version} = JSON.parse(await fs.readFile(path.join(directory, 'command.json'), 'utf8'));
  const script = path.join(directory, version, 'store_update.py');
  const child = spawn(python, [script, base], {
    cwd: directory, windowsHide: true, stdio: 'ignore'
  });
  child.on('error', () => {}); // Python may have been removed since installation.
  child.unref();
}

function scheduleStoreCheck(app, base, check = checkStore) {
  let lastCheck = -Infinity;
  let timer;
  function onFocus() {
    if (timer || Date.now() - lastCheck < 6 * 60 * 60 * 1000) return;
    timer = setTimeout(() => {
      timer = undefined;
      lastCheck = Date.now();
      void check(base).catch(() => {});
    }, 15000);
    timer.unref();
  }
  app.on('browser-window-focus', onFocus);
  app.once('will-quit', () => {
    app.off('browser-window-focus', onFocus);
    clearTimeout(timer);
  });
}

module.exports = {scheduleStoreCheck};
