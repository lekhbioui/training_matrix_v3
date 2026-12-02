const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/matrix/js/leader-historical-bulk.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));
const initial = {
    lines: [{id: 1, label: 'Line 1'}, {id: 2, label: 'Line 2'}],
    tasks_by_line: {'1': [{id: 11, label: 'Task 11'}], '2': [{id: 22, label: 'Task 22'}]},
};

function setup(fetch, data = initial) {
    const control = (name, value) => ({
        name, value, children: [],
        replaceChildren(...children) { this.children = children; },
        matches(selector) {
            if (selector.startsWith('input')) return name === 'employees';
            return selector.includes('-line') ? name.endsWith('-line') : name.endsWith('-task');
        },
    });
    function makeRow() {
        const line = control('events-0-line', '1');
        const task = control('events-0-task', '11');
        const row = {line, task, date: '2020-01-10', querySelector: selector => selector.includes('-line') ? line : task};
        line.closest = task.closest = () => row;
        return row;
    }
    const rows = {
        children: [makeRow()],
        querySelectorAll() { return this.children; },
        insertAdjacentHTML() { this.children.push(makeRow()); },
        get lastElementChild() { return this.children.at(-1); },
        setAttribute(key, value) { this[key] = value; },
    };
    const selection = [Object.assign(control('employees', '7'), {checked: true}),
                       Object.assign(control('employees', '8'), {checked: false})];
    const preview = {removed: false, remove() { this.removed = true; }};
    const buttons = [{disabled: false}];
    const handlers = {};
    const form = {
        dataset: {optionsUrl: '/supervisor/leader-historical-bulk/options/'},
        addEventListener(type, handler) { handlers[type] = handler; },
        querySelectorAll(selector) {
            if (selector.startsWith('input')) return selection.filter(input => input.checked);
            if (selector.startsWith('button')) return buttons;
            return preview.removed ? [] : [preview];
        },
    };
    const status = {textContent: ''};
    const add = {addEventListener(type, handler) { this.click = handler; }};
    const total = {value: '1'};
    const elements = {
        'leader-bulk-form': form, 'leader-event-rows': rows, 'leader-options-status': status,
        'leader-initial-options': {textContent: JSON.stringify(data)},
        'leader-add-event': add, 'id_events-TOTAL_FORMS': total,
        'leader-empty-event': {innerHTML: '<article>__prefix__</article>'},
    };
    const document = {getElementById: id => elements[id], createElement: () => ({value: '', textContent: ''})};
    vm.runInNewContext(source, {document, fetch, URL, AbortController,
        window: {location: {href: 'https://matrix.test/supervisor/leader-historical-bulk/'}}});
    return {rows, selection, preview, buttons, status, add, total,
        change(target) { handlers.change({target}); }, input() { handlers.input(); }};
}

test('initial server choices and preview survive initialization', () => {
    const page = setup(() => { throw new Error('No initial request expected'); });
    assert.equal(page.rows.children[0].line.value, '1');
    assert.equal(page.rows.children[0].task.value, '11');
    assert.equal(page.preview.removed, false);
});

test('chef change clears lines, tasks and preview immediately, preserving dates', async () => {
    let resolve;
    let request;
    const page = setup((url, options) => {
        request = {url, options};
        return new Promise(done => { resolve = done; });
    });
    page.selection[1].checked = true;
    page.change(page.selection[1]);
    const row = page.rows.children[0];
    assert.equal(row.line.value, '');
    assert.equal(row.task.value, '');
    assert.equal(row.date, '2020-01-10');
    assert.equal(page.preview.removed, true);
    assert.equal(page.buttons[0].disabled, true);
    assert.deepEqual(request.url.searchParams.getAll('employees'), ['7', '8']);
    resolve({ok: true, json: async () => ({lines: [{id: 2, label: 'Common line'}], tasks_by_line: {'2': initial.tasks_by_line['2']}})});
    await flush();
    assert.equal(row.line.children.length, 2);
    assert.equal(row.line.children[1].value, '2');
    assert.equal(row.line.value, '');
    assert.equal(page.buttons[0].disabled, false);
});

test('line change resets the task and exposes only matching tasks', () => {
    const page = setup(() => {});
    const row = page.rows.children[0];
    row.line.value = '2';
    page.change(row.line);
    assert.equal(row.task.value, '');
    assert.deepEqual(Array.from(row.task.children, option => option.value), ['', '22']);
    assert.equal(page.preview.removed, true);
});

test('slow previous response cannot restore obsolete lines', async () => {
    const pending = [];
    const page = setup((url, options) => new Promise(resolve => pending.push({resolve, options})));
    page.change(page.selection[0]);
    page.selection[1].checked = true;
    page.change(page.selection[1]);
    assert.equal(pending[0].options.signal.aborted, true);
    pending[1].resolve({ok: true, json: async () => ({lines: [{id: 2, label: 'Current'}], tasks_by_line: {}})});
    await flush();
    pending[0].resolve({ok: true, json: async () => initial});
    await flush();
    assert.equal(page.rows.children[0].line.children.length, 2);
    assert.equal(page.rows.children[0].line.children[1].value, '2');
});

test('no common line is explained and leaves both choices empty', async () => {
    const page = setup(async () => ({ok: true, json: async () => ({lines: [], tasks_by_line: {}})}));
    page.change(page.selection[0]);
    await flush();
    assert.match(page.status.textContent, /Aucune ligne commune/);
    assert.equal(page.rows.children[0].line.children.length, 1);
    assert.equal(page.rows.children[0].task.children.length, 1);
});

test('empty chef selection makes no request and clears descendants', async () => {
    const page = setup(() => { throw new Error('No request expected'); });
    page.selection[0].checked = false;
    page.change(page.selection[0]);
    await flush();
    assert.match(page.status.textContent, /Sélectionnez les chefs/);
    assert.equal(page.rows.children[0].line.value, '');
    assert.equal(page.buttons[0].disabled, false);
});

test('new rows inherit common lines with blank line and task; row limit is enforced', () => {
    const page = setup(() => {});
    page.add.click();
    assert.equal(page.total.value, 2);
    const added = page.rows.lastElementChild;
    assert.equal(added.line.children.length, 3);
    assert.equal(added.line.value, '');
    assert.equal(added.task.children.length, 1);
    page.total.value = '20';
    page.add.click();
    assert.equal(page.rows.children.length, 2);
});

test('failed request does not restore unauthorized choices; editing invalidates preview', async () => {
    const page = setup(async () => ({ok: false, json: async () => ({error: 'Accès refusé'})}));
    page.change(page.selection[0]);
    await flush();
    assert.match(page.status.textContent, /Accès refusé/);
    assert.equal(page.rows.children[0].line.value, '');
    assert.equal(page.buttons[0].disabled, false);
    page.input();
    assert.equal(page.preview.removed, true);
});
