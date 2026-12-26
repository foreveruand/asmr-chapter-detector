import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js is unavailable')
def test_review_time_format_and_validation():
    root = Path(__file__).resolve().parents[1]
    script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('web/app.js', 'utf8');
const code = source.slice(source.indexOf('function formatTime'), source.indexOf("['start','end','manual-start'"));
const context = {}; vm.createContext(context); vm.runInContext(code, context);
assert.strictEqual(context.formatTime(1739.25), '00:28:59');
assert.strictEqual(context.parseTime('013025'), 5425);
assert.strictEqual(context.parseTime('01:30:25.125'), 5425.125);
assert.strictEqual(context.parseTime(context.formatTime(360000.75)), 360000);
assert.throws(() => context.parseTime('01:60:00'));
assert.throws(() => context.parseTime(''));
'''
    subprocess.run(['node', '-e', script], cwd=root, check=True)


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js is unavailable')
def test_file_refresh_ignores_out_of_order_responses():
    root = Path(__file__).resolve().parents[1]
    script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('web/app.js', 'utf8');
const code = source.slice(source.indexOf('let filesRequest=0;'), source.indexOf("$('scan').onclick"));
const button = {}, list = {items: [], replaceChildren() { this.items = []; }};
const pending = [];
const context = {$: id => id === 'refresh-files' ? button : list,
  action: fn => fn(), api: () => new Promise(resolve => pending.push(resolve)),
  option: (el, value) => el.items.push(value)};
vm.createContext(context); vm.runInContext(code, context);
(async () => {
  const first = button.onclick(), second = button.onclick();
  pending[1](['new.flac']); await second;
  pending[0](['old.flac']); await first;
  assert.deepStrictEqual(list.items, ['new.flac']);
})().catch(e => { console.error(e); process.exitCode = 1; });
'''
    subprocess.run(['node', '-e', script], cwd=root, check=True)
