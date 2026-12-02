(function () {
    'use strict';

    function initialize() {
        document.querySelectorAll('[data-operator-search]').forEach(function (input) {
            const select = document.getElementById(input.dataset.operatorSearch);
            if (!select || select.disabled || input.dataset.operatorSearchReady) return;
            input.dataset.operatorSearchReady = 'true';

            // Keep the original nodes, including line metadata and duplicate values.
            const options = Array.from(select.options);
            function filter() {
                const selected = select.options[select.selectedIndex];
                const query = input.value.trim().toUpperCase();
                const visible = options.filter(function (option) {
                    return !query || !option.value || option === selected
                        || (option.dataset.matricule || '').toUpperCase().includes(query);
                });
                select.replaceChildren(...visible);
                // Retain the precise option when an operator has several lines.
                select.selectedIndex = visible.indexOf(selected);
            }

            input.addEventListener('input', filter);
            select.addEventListener('change', filter);
            // Existing row shortcuts can restore choices before selecting an operator.
            select.addEventListener('operator-search:reset', function () {
                input.value = '';
                filter();
            });
            if (input.form) {
                input.form.addEventListener('reset', function () {
                    input.value = '';
                    filter();
                });
            }
            filter();
        });
    }

    if (document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', initialize);
    } else {
        initialize();
    }
})();
