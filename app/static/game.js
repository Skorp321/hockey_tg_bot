const eventType = document.getElementById('event_type');
const gameFields = document.getElementById('game-fields');
function updateGameFields() {
    const capacity = document.getElementById('max_participants');
    if (capacity.value === capacity.defaultValue || capacity.value === '33') {
        capacity.value = eventType.value === 'game' ? '33' : capacity.defaultValue;
    }
    gameFields.hidden = eventType.value !== 'game';
    gameFields.querySelectorAll('input').forEach(input => input.disabled = gameFields.hidden);
}
eventType.addEventListener('change', updateGameFields);
updateGameFields();

document.getElementById('meeting_time').addEventListener('input', event => {
    const field = event.target;
    if (/^\d{3,4}$/.test(field.value)) field.value = field.value.slice(0, 2) + ':' + field.value.slice(2);
});

function renderAttendance(section, groups, trainingId) {
    const list = section.querySelector('.game-groups');
    list.replaceChildren();
    for (const [title, players] of Object.entries(groups)) {
        const group = document.createElement('div');
        const heading = document.createElement('strong');
        heading.textContent = title;
        group.append(heading);
        for (const player of players) {
            const row = document.createElement('div');
            row.className = 'game-player';
            const name = document.createElement('span');
            name.textContent = player.name;
            const answer = document.createElement('b');
            answer.textContent = player.status;
            answer.className = player.status === '+' ? 'text-success' : 'text-danger';
            row.append(name, answer);
            if (player.unlinked) {
                const link = document.createElement('button');
                link.className = 'btn btn-sm btn-light';
                link.textContent = '@';
                link.title = 'Привязать Telegram';
                link.onclick = async () => {
                    const username = prompt('Логин Telegram для ' + player.name);
                    if (!username) return;
                    const response = await fetch('/player/' + player.user_id + '/telegram', {
                        method: 'POST', body: new URLSearchParams({username})
                    });
                    const result = await response.json();
                    if (result.success) loadParticipants(trainingId);
                    else alert(result.error);
                };
                row.append(link);
            }
            if (player.status !== '+') {
                const button = document.createElement('button');
                button.className = 'btn btn-sm btn-outline-success';
                button.textContent = '+ Будет';
                button.onclick = async () => {
                    button.disabled = true;
                    try {
                        const response = await fetch(`/training/${trainingId}/confirm/${player.user_id}`, {method: 'POST'});
                        const result = await response.json();
                        if (!result.success) return alert(result.error || 'Не удалось добавить игрока');
                        loadParticipants(trainingId);
                    } catch {
                        alert('Проверьте соединение и обновите список.');
                    } finally {
                        button.disabled = false;
                    }
                };
                row.append(button);
            }
            group.append(row);
        }
        list.append(group);
    }
}
