(() => {
    'use strict';
    const form = document.getElementById('bulk-form');
    if (!form) return;
    const line = document.getElementById('id_line');
    const operators = document.getElementById('bulk-operators');
    const status = document.getElementById('operator-status');
    const template = document.getElementById('empty-event');
    let version = 0;
    let controller;

    function resetTasks(tasks) {
        const selects = [
            ...form.querySelectorAll('select[name$="-task"]'),
            ...template.content.querySelectorAll('select[name$="-task"]'),
        ];
        for (const select of selects) {
            const options = [{id: '', label: '---------'}, ...tasks].map(task => {
                const option = document.createElement('option');
                option.value = String(task.id);
                option.textContent = task.label;
                return option;
            });
            select.replaceChildren(...options);
            select.value = '';
        }
    }

    line.addEventListener('change', async () => {
        const current = ++version;
        if (controller) controller.abort();
        controller = new AbortController();
        // Remove selections and signed previews immediately, before the response.
        operators.replaceChildren();
        document.getElementById('operator-errors').replaceChildren();
        form.querySelectorAll('[data-bulk-dependent]').forEach(section => section.remove());
        resetTasks([]);
        const buttons = [...form.querySelectorAll('button[type="submit"]')];
        buttons.forEach(button => { button.disabled = true; });
        operators.setAttribute('aria-busy', 'true');
        status.textContent = line.value ? 'Chargement des opérateurs…' : 'Sélectionnez une ligne pour afficher ses opérateurs.';
        try {
            if (!line.value) return;
            const url = new URL(form.dataset.optionsUrl, window.location.href);
            url.searchParams.set('line', line.value);
            const response = await fetch(url, {
                credentials: 'same-origin', cache: 'no-store',
                headers: {Accept: 'application/json'}, signal: controller.signal,
            });
            if (!response.ok) throw new Error('Options unavailable');
            const data = await response.json();
            if (current !== version) return;
            for (const [index, employee] of data.employees.entries()) {
                const label = document.createElement('label');
                const checkbox = document.createElement('input');
                checkbox.type = 'checkbox';
                checkbox.name = 'employees';
                checkbox.id = `id_employees_${index}`;
                checkbox.value = String(employee.id);
                label.htmlFor = checkbox.id;
                label.append(checkbox, document.createTextNode(` ${employee.label}`));
                operators.append(label);
            }
            resetTasks(data.tasks);
            status.textContent = data.employees.length
                ? `${data.employees.length} opérateur(s) actif(s) sur cette ligne. Sélectionnez les opérateurs à former.`
                : 'Aucun opérateur actif autorisé actuellement affecté à cette ligne.';
        } catch (error) {
            if (current !== version) return;
            status.textContent = 'Chargement impossible. Utilisez « Charger les tâches de cette ligne » pour réessayer.';
        } finally {
            if (current === version) {
                buttons.forEach(button => { button.disabled = false; });
                operators.setAttribute('aria-busy', 'false');
            }
        }
    });
})();
