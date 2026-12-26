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
assert.strictEqual(context.formatTime(1739.25), '00:28:59.25');
assert.strictEqual(context.parseTime('013025'), 5425);
assert.strictEqual(context.parseTime('01:30:25.125'), 5425.125);
assert.strictEqual(context.parseTime(context.formatTime(360000.75)), 360000.75);
assert.throws(() => context.parseTime('01:60:00'));
assert.throws(() => context.parseTime(''));
'''
    subprocess.run(['node', '-e', script], cwd=root, check=True)
