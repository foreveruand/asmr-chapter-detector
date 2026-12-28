import shutil
import subprocess
from pathlib import Path

import pytest


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js is unavailable')
def test_dynamic_settings_are_attached_before_lookup():
    root = Path(__file__).resolve().parents[1]
    script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('web/app.js', 'utf8');
const code = source.slice(source.indexOf('const settingsCard='), source.indexOf('const ocrEnabledLabel='));
class Element {
  constructor() { this.children=[]; this.parentElement=null; this.id=''; }
  append(...items) { for (const item of items) if (item instanceof Element) { item.parentElement=this; this.children.push(item); } }
  insertBefore(item, before) { item.parentElement=this; this.children.splice(this.children.indexOf(before), 0, item); }
  querySelector() { return new Element(); }
}
const body = new Element(), card = new Element(), save = new Element();
save.id='settings-save'; body.append(card); card.append(save);
for (const id of ['webdav-settings','emby-settings']) { const el=new Element(); el.id=id; body.append(el); }
function find(node, id) { if (node.id===id) return node; for (const child of node.children) { const found=find(child,id); if (found) return found; } return null; }
const document = {createElement: () => new Element(), getElementById: id => find(body,id)};
const context = {document, $: id => document.getElementById(id)};
vm.createContext(context); vm.runInContext(code, context);
assert.strictEqual(document.getElementById('review-threshold').max, '100');
assert.strictEqual(document.getElementById('merge-gap').max, '3600');
assert.strictEqual(document.getElementById('emby-threshold').max, '100');
assert.strictEqual(card.children[0].children.some(el => el.children.some(child => child.id === 'merge-gap')), true);
'''
    subprocess.run(['node', '-e', script], cwd=root, check=True)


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


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js is unavailable')
def test_page_settings_save_only_its_own_fields():
    root = Path(__file__).resolve().parents[1]
    script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('web/app.js', 'utf8');
const code = source.slice(source.indexOf('async function saveSettings'), source.indexOf("$('settings-save').onclick"));
const elements = {'emby-url': {value:'http://example.invalid'}, 'emby-db': {value:'/db'}, 'emby-token': {value:'token'}, 'emby-auto': {checked:false}, 'emby-threshold': {value:'2'}};
const calls = [], pill = {};
const context = {$: id => elements[id], state: {settings: {}}, document: {querySelector: () => pill}, notify: () => {}, api: async (path, data) => {calls.push({path,data}); return {settings:{},secret_status:{emby_token:true},auto_emby:'off'}}};
vm.createContext(context); vm.runInContext(code, context);
(async () => {await context.saveSettings('emby'); assert.deepStrictEqual(Object.keys(calls[0].data).sort(), ['emby_auto','emby_db','emby_threshold','emby_token','emby_url']); assert.strictEqual(elements['emby-token'].value,'');})().catch(e => {console.error(e);process.exitCode=1});
'''
    subprocess.run(['node', '-e', script], cwd=root, check=True)


def test_tasks_backups_and_logs_have_distinct_pages():
    from html.parser import HTMLParser
    class Pages(HTMLParser):
        def __init__(self):
            super().__init__(); self.page = None; self.locations = {}
        def handle_starttag(self, tag, attrs):
            attrs = dict(attrs)
            if tag == 'section': self.page = attrs.get('id')
            if 'id' in attrs: self.locations[attrs['id']] = self.page
        def handle_endtag(self, tag):
            if tag == 'section': self.page = None
    parser = Pages()
    parser.feed((Path(__file__).resolve().parents[1] / 'web/index.html').read_text())
    for element, page in [('videos','tasks'), ('task-history','tasks'), ('feature-history','tasks'), ('restore','backup'), ('webdav-settings','backup'), ('service-log','logs'), ('event-log','logs'), ('emby-settings','emby'), ('watch-dir','monitor')]:
        assert parser.locations[element] == page


@pytest.mark.skipif(not shutil.which('node'), reason='Node.js is unavailable')
def test_log_filter_keeps_only_requested_severity():
    root = Path(__file__).resolve().parents[1]
    script = r'''
const fs = require('fs'), vm = require('vm'), assert = require('assert');
const source = fs.readFileSync('web/app.js', 'utf8');
const code = source.slice(source.indexOf('let currentLogs=[];'), source.indexOf('async function refreshTasks'));
function element(){return {children:[],replaceChildren(){this.children=[]},append(child){this.children.push(child)}}}
const els = {'service-log':element(),'event-log':element(),'log-level':{value:'WARNING'}};
const ctx = {$: id=>els[id],document:{createElement:element},text:(el,value)=>{el.textContent=value}};
vm.createContext(ctx); vm.runInContext(code,ctx);
ctx.renderLogs({logs:[{time:1,level:'DEBUG',message:'debug'},{time:2,level:'INFO',message:'info'},{time:3,level:'ERROR',message:'error'}]});
assert.strictEqual(els['service-log'].children.length,1);
assert(els['service-log'].children[0].textContent.includes('ERROR'));
els['log-level'].value='DEBUG';ctx.renderServiceLogs();assert.strictEqual(els['service-log'].children.length,3);
'''
    subprocess.run(['node', '-e', script], cwd=root, check=True)
