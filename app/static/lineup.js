function openLineup(trainingId, {training_date, participants}) {
    const modal = document.getElementById('lineup');
    const first = document.getElementById('lineup-first');
    const groups = document.getElementById('lineup-groups');
    const preview = document.getElementById('lineup-text');
    const copy = document.getElementById('lineup-copy');
    const status = document.getElementById('lineup-status');
    const storageKey = 'lineup:' + trainingId;
    const details = document.getElementById('participants-row-' + trainingId);
    const roles = {forward: 'нападающий', defender: 'защитник'};
    const players = new Map();
    for (const player of participants) {
        const row = details.querySelector(`tr[data-participant-id="${player.id}"]`);
        if (!row) continue;
        const jersey = row.querySelector('input[name^="jersey-type"]:checked')?.value;
        const position = row.querySelector('input[name^="position-type"]:checked')?.value;
        const role = player.goalkeeper ? 'вратарь' : roles[position];
        players.set(String(player.id), {name: player.name, jersey, role});
    }
    document.getElementById('lineup-date').textContent = training_date;

    function playerSelect(select, placeholder, id, color) {
        select.className = 'form-select lineup-player';
        select.replaceChildren(new Option(placeholder, ''));
        for (const [key, player] of players) {
            if (color && player.jersey !== color) continue;
            const label = player.role ? player.name + ' · ' + player.role : player.name;
            select.add(new Option(label, key));
        }
        if (select.options.length === 1) select.options[0].text = 'Нет игроков этого цвета';
        if (id && (!color || players.get(id)?.jersey === color)) select.value = id;
    }

    function addGroup(color, ids = []) {
        const group = document.getElementById('lineup-group').content.firstElementChild.cloneNode(true);
        const colorSelect = group.querySelector('select');
        colorSelect.value = color;
        function fillSlots(values) {
            const jersey = colorSelect.value === 'Светлые' ? 'light' : 'dark';
            group.querySelectorAll('.lineup-player').forEach((select, index) => {
                playerSelect(select, select.getAttribute('aria-label'), values[index], jersey);
            });
        }
        colorSelect.onchange = () => fillSlots([]);
        group.querySelector('button').onclick = () => {
            group.remove();
            update();
        };
        for (let n = 0; n < 3; n++) {
            const select = document.createElement('select');
            const label = 'Игрок ' + (n + 1);
            select.setAttribute('aria-label', label);
            select.className = 'lineup-player';
            group.append(select);
        }
        fillSlots(ids);
        groups.append(group);
        return group;
    }

    function update() {
        const selected = new Set();
        const draft = {first: first.value, groups: []};
        const blocks = [];
        if (first.value) selected.add(first.value);
        for (const [index, group] of Array.from(groups.children).entries()) {
            group.querySelector('legend').textContent = 'Звено ' + (index + 1);
            const color = group.querySelector('select').value;
            const ids = [];
            const names = [];
            for (const select of group.querySelectorAll('.lineup-player')) {
                if (selected.has(select.value)) select.value = '';
                ids.push(select.value);
                if (select.value) {
                    selected.add(select.value);
                    names.push(players.get(select.value).name);
                }
            }
            draft.groups.push({color, ids});
            if (names.length) blocks.push([color, ...names].join('\n'));
        }
        for (const select of modal.querySelectorAll('.lineup-player')) {
            for (const option of select.options) {
                option.disabled = selected.has(option.value) && !option.selected;
            }
        }
        const heading = first.value ? players.get(first.value).name : '';
        preview.value = [heading, blocks.join('\n\n')].filter(Boolean).join('\n');
        copy.disabled = !preview.value;
        status.textContent = '';
        document.getElementById('lineup-count').textContent = 'Выбрано ' + selected.size + ' из ' + players.size;
        try {
            localStorage.setItem(storageKey, JSON.stringify(draft));
        } catch {
            status.textContent = 'Черновик не сохранён';
        }
    }

    let draft;
    try {
        draft = JSON.parse(localStorage.getItem(storageKey));
    } catch {
        draft = null;
    }
    playerSelect(first, 'Без первой строки', draft?.first);
    groups.replaceChildren();
    for (const group of draft?.groups ?? [{color: 'Темные'}, {color: 'Светлые'}]) {
        addGroup(group.color, group.ids);
    }
    modal.onchange = update;
    document.getElementById('lineup-add').onclick = () => {
        const lastColor = groups.lastElementChild?.querySelector('select').value;
        const group = addGroup(lastColor === 'Темные' ? 'Светлые' : 'Темные');
        update();
        group.querySelector('.lineup-player').focus();
    };
    copy.onclick = async () => {
        try {
            await navigator.clipboard.writeText(preview.value);
            status.textContent = 'Скопировано';
        } catch {
            preview.focus();
            preview.select();
            status.textContent = 'Скопируйте выделенный текст';
        }
    };
    update();
    bootstrap.Modal.getOrCreateInstance(modal).show();
}
