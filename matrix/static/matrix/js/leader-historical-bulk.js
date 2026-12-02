(() => {
    'use strict';
    const form = document.getElementById('leader-bulk-form');
    if (!form) return;
    const rows = document.getElementById('leader-event-rows');
    const status = document.getElementById('leader-options-status');
    let options = JSON.parse(document.getElementById('leader-initial-options').textContent);
    let version = 0;
    let controller;

    function clearPreview() {
        form.querySelectorAll('[data-leader-preview]').forEach(section => section.remove());
    }

    function replaceOptions(select, values, preserve = false) {
        const previous = preserve ? select.value : '';
        select.replaceChildren(...[{id: '', label: '---------'}, ...values].map(value => {
            const option = document.createElement('option');
            option.value = String(value.id);
            option.textContent = value.label;
            return option;
        }));
        select.value = values.some(value => String(value.id) === previous) ? previous : '';
    }

    function populateRow(row, preserve = false) {
        const line = row.querySelector('select[name$="-line"]');
        replaceOptions(line, options.lines, preserve);
        replaceOptions(row.querySelector('select[name$="-task"]'), options.tasks_by_line[line.value] || [], preserve);
    }

    function updateStatus() {
        const selected = form.querySelectorAll('input[name="employees"]:checked').length;
        status.textContent = !selected
            ? 'Sélectionnez les chefs pour afficher leurs lignes communes.'
            : options.lines.length
                ? `${options.lines.length} ligne(s) commune(s). Choisissez une ligne puis un poste pour chaque formation.`
                : 'Aucune ligne commune aux chefs sélectionnés. Modifiez la sélection ou créez des lots distincts.';
    }

    async function reloadLines() {
        const current = ++version;
        if (controller) controller.abort();
        controller = new AbortController();
        options = {lines: [], tasks_by_line: {}};
        rows.querySelectorAll('.event').forEach(row => populateRow(row));
        clearPreview();
        const selected = [...form.querySelectorAll('input[name="employees"]:checked')];
        const buttons = [...form.querySelectorAll('button[type="submit"]')];
        buttons.forEach(button => { button.disabled = true; });
        rows.setAttribute('aria-busy', 'true');
        status.textContent = 'Chargement des lignes communes…';
        try {
            if (!selected.length) {
                updateStatus();
                return;
            }
            const url = new URL(form.dataset.optionsUrl, window.location.href);
            selected.forEach(checkbox => url.searchParams.append('employees', checkbox.value));
            const response = await fetch(url, {
                credentials: 'same-origin', cache: 'no-store',
                headers: {Accept: 'application/json'}, signal: controller.signal,
            });
            const data = await response.json();
            if (current !== version) return;
            if (!response.ok) throw new Error(data.error || 'Chargement impossible.');
            options = data;
            rows.querySelectorAll('.event').forEach(row => populateRow(row));
            updateStatus();
        } catch (error) {
            if (current === version) status.textContent = `${error.message} Modifiez la sélection pour réessayer.`;
        } finally {
            if (current === version) {
                buttons.forEach(button => { button.disabled = false; });
                rows.setAttribute('aria-busy', 'false');
            }
        }
    }

    form.addEventListener('change', event => {
        clearPreview();
        if (event.target.matches('input[name="employees"]')) {
            reloadLines();
        } else if (event.target.matches('select[name$="-line"]')) {
            const row = event.target.closest('.event');
            replaceOptions(row.querySelector('select[name$="-task"]'), options.tasks_by_line[event.target.value] || []);
        }
    });
    form.addEventListener('input', clearPreview);
    document.getElementById('leader-add-event').addEventListener('click', () => {
        const total = document.getElementById('id_events-TOTAL_FORMS');
        const count = Number(total.value);
        if (count >= 20) return;
        rows.insertAdjacentHTML('beforeend', document.getElementById('leader-empty-event').innerHTML.replaceAll('__prefix__', String(count)));
        total.value = count + 1;
        populateRow(rows.lastElementChild);
        clearPreview();
    });
    rows.querySelectorAll('.event').forEach(row => populateRow(row, true));
    updateStatus();
})();
