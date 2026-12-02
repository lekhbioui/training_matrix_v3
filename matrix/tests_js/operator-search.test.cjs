const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const test = require('node:test');
const vm = require('node:vm');

const source = fs.readFileSync(path.join(__dirname, '../static/matrix/js/operator-search.js'), 'utf8');

function setup(id, selectedIndex = 0, loading = false) {
    const original = [
        {value: '', dataset: {}, text: 'Choose an operator'},
        {value: '1', dataset: {matricule: 'ABC-001', lineId: 'A'}, text: 'Alice'},
        {value: '2', dataset: {matricule: 'XYZ-002', lineId: 'B'}, text: 'Bob'},
        {value: '2', dataset: {matricule: 'XYZ-002', lineId: 'C'}, text: 'Bob on C'},
    ];
    const select = new EventTarget();
    Object.assign(select, {options: [...original], selectedIndex});
    select.replaceChildren = (...options) => {select.options = options; select.selectedIndex = options.length ? 0 : -1;};
    Object.defineProperty(select, 'value', {
        get: () => select.options[select.selectedIndex]?.value || '',
        set: value => {select.selectedIndex = select.options.findIndex(option => option.value === value);},
    });
    const input = new EventTarget();
    Object.assign(input, {dataset: {operatorSearch: id}, value: '', form: new EventTarget()});
    const document = new EventTarget();
    Object.assign(document, {
        readyState: loading ? 'loading' : 'complete',
        querySelectorAll: () => [input], getElementById: key => key === id ? select : null,
    });
    vm.runInNewContext(source, {document});
    const search = value => {input.value = value; input.dispatchEvent(new Event('input'));};
    return {original, select, input, document, search};
}

for (const id of ['id_employee', 'employeeSelect', 'employee_select']) {
    test(`${id}: partial case insensitive search and full restoration`, () => {
        const {select, search, original} = setup(id);
        search('  aBc-0  ');
        assert.deepEqual(select.options, [original[0], original[1]]);
        search('xyz');
        assert.deepEqual(select.options, [original[0], original[2], original[3]]);
        search('Alice'); // Match the matricule, not the label/name.
        assert.deepEqual(select.options, [original[0]]);
        search('');
        assert.deepEqual(select.options, original);
        assert.equal(select.selectedIndex, 0);
    });

    test(`${id}: exact selected option, line metadata and dependent events survive`, () => {
        const {select, search, original} = setup(id, 3);
        let changes = 0;
        select.addEventListener('change', () => {changes++;});
        search('abc');
        assert.equal(select.options[select.selectedIndex], original[3]);
        assert.equal(select.options[select.selectedIndex].dataset.lineId, 'C');
        assert.equal(changes, 0);
        select.value = '1';
        select.dispatchEvent(new Event('change'));
        assert.equal(changes, 1);
        assert.equal(select.options[select.selectedIndex], original[1]);
        search('');
        assert.deepEqual(select.options, original);
        assert.equal(select.value, '1');
        assert.equal(changes, 1);
    });

    test(`${id}: shortcuts restore hidden choices without adding any operators`, () => {
        const {select, input, search, original} = setup(id);
        search('abc');
        assert.equal(select.options.includes(original[2]), false);
        select.dispatchEvent(new Event('operator-search:reset'));
        assert.equal(input.value, '');
        assert.deepEqual(select.options, original);
        select.value = '2';
        assert.equal(select.value, '2');
        search('no-such-matricule');
        assert.deepEqual(select.options, [original[0], original[2]]);
        input.form.dispatchEvent(new Event('reset'));
        assert.deepEqual(select.options, original);
        assert.equal(input.value, '');
    });
}

test('initialization waits for DOM readiness and is idempotent', () => {
    const {input, document, search, select, original} = setup('employee_select', 0, true);
    assert.equal(input.dataset.operatorSearchReady, undefined);
    document.dispatchEvent(new Event('DOMContentLoaded'));
    search('xyz');
    document.dispatchEvent(new Event('DOMContentLoaded'));
    search('');
    assert.deepEqual(select.options, original);
});
