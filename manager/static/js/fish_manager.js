document.addEventListener('DOMContentLoaded', function () {
    const itemModal = document.getElementById('fishModal');
    if (!itemModal) return;

    const modalTitle = itemModal.querySelector('.modal-title');
    const form = itemModal.querySelector('#fish-form');

    document.getElementById('addFishBtn').addEventListener('click', function () {
        modalTitle.textContent = '添加新鱼';
        form.action = addUrl;
        form.reset();
        if (form.elements['sell_currency']) {
            form.elements['sell_currency'].value = 'coins';
        }
        if (form.elements['is_event_only']) {
            form.elements['is_event_only'].checked = false;
        }
        if (form.elements['event_id']) {
            form.elements['event_id'].value = '';
        }
    });

    document.querySelectorAll('.edit-btn').forEach(button => {
        button.addEventListener('click', function () {
            const data = JSON.parse(this.dataset.itemJson);
            modalTitle.textContent = `编辑鱼类: ${data.name}`;
            form.action = `${editUrlBase}/${data.fish_id}`;
            for (const key in data) {
                const el = form.elements[key];
                if (!el) continue;
                if (el.type === 'checkbox') {
                    el.checked = Boolean(data[key]);
                } else {
                    el.value = data[key] !== null && data[key] !== undefined ? data[key] : '';
                }
            }
            if (form.elements['sell_currency']) {
                form.elements['sell_currency'].value = data.sell_currency || 'coins';
            }
            if (form.elements['is_event_only']) {
                form.elements['is_event_only'].checked = Boolean(data.is_event_only);
            }
            if (form.elements['event_id']) {
                form.elements['event_id'].value = (data.event_id !== null && data.event_id !== undefined) ? String(data.event_id) : '';
            }
        });
    });
});
