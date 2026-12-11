const picker = document.querySelector('.date-picker');
const dateField = picker.querySelector('input');
const toggle = picker.querySelector('.date-toggle');
const popup = picker.querySelector('.date-popup');
const modal = picker.closest('.modal');
const timeField = modal.querySelector('.time-input');

function renderMonth(calendar, month, onSelect) {
    const year = month.getFullYear();
    const index = month.getMonth();
    const length = new Date(year, index + 1, 0).getDate();
    const today = new Date();
    today.setHours(0, 0, 0, 0);
    const days = calendar.querySelector('.days');
    const title = month.toLocaleString('ru', {month: 'long'});
    calendar.querySelector('h2').textContent = title + ' ' + year;
    days.replaceChildren();
    for (let day = 1; day <= length; day++) {
        const date = new Date(year, index, day);
        const key = date.toLocaleDateString('sv-SE');
        const row = onSelect ? null : document.querySelector('tr[data-date="' + key + '"]');
        const button = document.createElement('button');
        button.type = 'button';
        button.textContent = day;
        if (day === 1) button.style.gridColumnStart = (date.getDay() + 6) % 7 + 1;
        if (date.getTime() === today.getTime()) button.setAttribute('aria-current', 'date');
        if (onSelect) button.setAttribute('aria-pressed', key === dateField.value);
        if (row) button.className = 'scheduled';
        button.disabled = !onSelect && !row && date < today;
        button.title = date.toLocaleDateString('ru');
        button.onclick = () => {
            if (onSelect) {
                onSelect(key);
                return;
            }
            if (!row) {
                dateField.value = key;
                bootstrap.Modal.getOrCreateInstance(modal).show();
                return;
            }
            const tab = document.getElementById(row.closest('.tab-pane').id + '-tab');
            tab.click();
            row.scrollIntoView({block: 'center', behavior: 'smooth'});
            row.animate([{backgroundColor: '#caf0d5'}, {backgroundColor: 'transparent'}], 1800);
        };
        days.append(button);
    }
    calendar.querySelectorAll('.month-nav button').forEach((button, direction) => {
        button.onclick = () => renderMonth(calendar, new Date(year, index + (direction ? 1 : -1), 1), onSelect);
    });
    calendar.querySelector('.today').onclick = () => {
        if (onSelect) onSelect(today.toLocaleDateString('sv-SE'));
        else renderMonth(calendar, today);
    };
}

function updateDate() {
    toggle.querySelector('span').textContent = dateField.value
        ? dateField.value.split('-').reverse().join('.')
        : 'Выберите дату';
    popup.hidden = true;
    toggle.setAttribute('aria-expanded', 'false');
}

modal.addEventListener('show.bs.modal', updateDate);
toggle.onclick = () => {
    if (!popup.hidden) return updateDate();
    const selected = dateField.value ? new Date(dateField.value + 'T00:00') : new Date();
    renderMonth(popup, selected, key => {
        dateField.value = key;
        updateDate();
        toggle.focus();
    });
    popup.hidden = false;
    toggle.setAttribute('aria-expanded', 'true');
};
modal.addEventListener('click', event => {
    if (!event.composedPath().includes(picker)) updateDate();
});
picker.addEventListener('keydown', event => {
    if (event.key === 'Escape' && !popup.hidden) {
        event.stopPropagation();
        updateDate();
        toggle.focus();
    }
});

timeField.addEventListener('input', () => {
    if (/^\d{3,4}$/.test(timeField.value)) {
        timeField.value = timeField.value.slice(0, 2) + ':' + timeField.value.slice(2);
    }
});
const agenda = document.querySelector('.agenda .month');
if (agenda) renderMonth(agenda, new Date());
