const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/matrix/js/historical-training-bulk.js'), 'utf8');
const flush = () => new Promise(resolve => setImmediate(resolve));

function setup(fetch) {
    const node = () => ({
        children: [], checked: false, value: '', textContent: '',
        append(...children) { this.children.push(...children); },
        replaceChildren(...children) { this.children = children; },
        setAttribute(key, value) { this[key] = value; },
    });
    const line = Object.assign(new EventTarget(), {value: '1'});
    const operators = node();
    operators.append(Object.assign(node(), {checked: true, value: 'old'}));
    const status = node();
    const errors = node();
    const selects = [Object.assign(node(), {value: 'old-task'})];
    const emptySelect = node();
    const buttons = [{disabled: false}, {disabled: false}];
    const dependent = [{removed: false, remove() { this.removed = true; }}];
    const form = {
        dataset: {optionsUrl: '/trainingrecords/historical-bulk/options/'},
        querySelectorAll(selector) {
            if (selector.startsWith('select')) return selects;
            if (selector.startsWith('button')) return buttons;
            return dependent;
        },
    };
    const elements = {
        'bulk-form': form, id_line: line, 'bulk-operators': operators,
        'operator-status': status, 'operator-errors': errors,
        'empty-event': {content: {querySelectorAll: () => [emptySelect]}},
    };
    const document = {
        getElementById: id => elements[id], createElement: node,
        createTextNode: text => ({textContent: text}),
    };
    vm.runInNewContext(source, {document, fetch, URL, AbortController,
        window: {location: {href: 'https://matrix.test/trainingrecords/historical-bulk/'}}});
    const change = value => { line.value = value; line.dispatchEvent(new Event('change')); };
    return {operators, status, buttons, selects, emptySelect, dependent, change};
}

test('changing line immediately clears selection and preview, then renders fresh unchecked operators', async () => {
    let resolve;
    const requests = [];
    const page = setup((url, options) => {
        requests.push({url, options});
        return new Promise(done => { resolve = done; });
    });
    page.change('2');
    assert.equal(page.operators.children.length, 0);
    assert.equal(page.dependent[0].removed, true);
    assert.equal(page.buttons[0].disabled, true);
    resolve({ok: true, json: async () => ({employees: [{id: 7, label: '<img src=x> (M7)'}], tasks: [{id: 8, label: 'Task'}]})});
    await flush();
    assert.equal(requests[0].url.searchParams.get('line'), '2');
    assert.equal(requests[0].options.cache, 'no-store');
    const checkbox = page.operators.children[0].children[0];
    assert.equal(checkbox.name, 'employees');
    assert.equal(checkbox.value, '7');
    assert.equal(checkbox.checked, false);
    assert.equal(page.operators.children[0].children[1].textContent, ' <img src=x> (M7)');
    assert.equal(page.selects[0].children[1].value, '8');
    assert.equal(page.emptySelect.children[1].value, '8');
    assert.equal(page.buttons[0].disabled, false);
});

test('a slow response for the previous line cannot restore its operators', async () => {
    const pending = [];
    const page = setup((url, options) => new Promise(resolve => pending.push({resolve, options})));
    page.change('1');
    page.change('2');
    assert.equal(pending[0].options.signal.aborted, true);
    pending[1].resolve({ok: true, json: async () => ({employees: [{id: 2, label: 'Second line'}], tasks: []})});
    await flush();
    pending[0].resolve({ok: true, json: async () => ({employees: [{id: 1, label: 'First line'}], tasks: []})});
    await flush();
    assert.equal(page.operators.children.length, 1);
    assert.equal(page.operators.children[0].children[0].value, '2');
});

test('clearing the line clears operators and makes no request', async () => {
    const page = setup(() => { throw new Error('No request expected'); });
    page.change('');
    await flush();
    assert.equal(page.operators.children.length, 0);
    assert.equal(page.selects[0].children.length, 1);
    assert.equal(page.buttons[0].disabled, false);
});

test('request failures keep selection empty and allow the server-rendered fallback', async () => {
    const page = setup(async () => ({ok: false}));
    page.change('2');
    await flush();
    assert.equal(page.operators.children.length, 0);
    assert.match(page.status.textContent, /Chargement impossible/);
    assert.equal(page.buttons[0].disabled, false);
    assert.equal(page.operators['aria-busy'], 'false');
});
