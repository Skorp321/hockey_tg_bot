from datetime import datetime

from sqlalchemy import delete, select
from telegram import InlineKeyboardButton, InlineKeyboardMarkup

from .models import Player, PositionType, Registration, TeamAssignment, TrainingDecline, UserPreferences

WEEKDAYS = ('Понедельник', 'Вторник', 'Среда', 'Четверг', 'Пятница', 'Суббота', 'Воскресенье')


async def game_roster(session, game):
    registered = {r.user_id: r for r in await session.scalars(
        select(Registration).where(Registration.training_id == game.id)
    )}
    declined = {r.user_id: r for r in await session.scalars(
        select(TrainingDecline).where(TrainingDecline.training_id == game.id)
    )}
    players = await session.execute(
        select(Player, UserPreferences).outerjoin(UserPreferences, Player.user_id == UserPreferences.user_id)
    )
    members = {player.user_id: (player, prefs) for player, prefs in players}
    ids = {uid for uid, (player, _) in members.items() if player.game_order is not None}
    ids.update(registered)
    ids.update(declined)
    groups = {'Вратари': [], 'Защитники': [], 'Нападающие': [], 'Без амплуа': []}
    for uid in ids:
        player, prefs = members.get(uid, (None, None))
        reg = registered.get(uid)
        name = next((item.display_name for item in (reg, prefs, player, declined.get(uid))
                     if item and item.display_name), None)
        name = (player and player.game_name) or name or (reg and reg.username) or (player and player.username) or 'Без имени'
        goalkeeper = reg.goalkeeper if reg else (player and player.goalkeeper) or (prefs and prefs.goalkeeper)
        position = (reg and reg.position_type) or (prefs and prefs.preferred_position_type)
        group = 'Без амплуа'
        if goalkeeper:
            group = 'Вратари'
        elif position:
            group = 'Защитники' if position.role == 'defender' else 'Нападающие'
        if player and player.game_role:
            group = {'goalkeeper': 'Вратари', 'defender': 'Защитники', 'forward': 'Нападающие'}[player.game_role]
        status = '+' if reg else '-' if uid in declined else ''
        groups[group].append({
            'user_id': uid, 'name': ' '.join(name.split()), 'status': status,
            'order': player.game_order if player and player.game_order is not None else 1000,
            'unlinked': uid < 0 and player is not None and not player.username,
        })
    for rows in groups.values():
        rows.sort(key=lambda row: (row['order'], row['name'].casefold(), row['user_id']))
    return {title: rows for title, rows in groups.items() if rows}


def game_text(game, groups):
    date = game.date_time
    lines = [game.game_title or '🏒 Игра', '', f'{WEEKDAYS[date.weekday()].upper()} {date:%d.%m.%Y}']
    if game.venue:
        lines.append(game.venue)
    if game.meeting_time:
        lines.append(f'СБОР — {game.meeting_time}')
    lines.append(f'Начало — {date:%H:%M}')
    for title, rows in groups.items():
        lines.extend(['', title + ':', ''])
        for number, row in enumerate(rows, 1):
            lines.append(f"{number}. {row['name']} {row['status']}".rstrip())
    return '\n'.join(lines)


def game_keyboard(game_id):
    return InlineKeyboardMarkup([
        [InlineKeyboardButton('Буду на игре', callback_data=f'game_yes_{game_id}')],
        [InlineKeyboardButton('Не могу присутствовать', callback_data=f'game_no_{game_id}')],
    ])


async def decline_game(session, game_id, user_id, name):
    reg = await session.scalar(select(Registration).filter_by(training_id=game_id, user_id=user_id))
    if reg:
        name = reg.display_name or reg.username or name
        await session.delete(reg)
        await session.execute(delete(TeamAssignment).filter_by(training_id=game_id, user_id=user_id))
    await session.merge(TrainingDecline(training_id=game_id, user_id=user_id, display_name=name))


async def confirm_game(session, game, user_id, username=None, full_name=None):
    """Вызывается с блокировкой игры, чтобы два ответа не заняли последнее место."""
    existing = await session.scalar(select(Registration).filter_by(training_id=game.id, user_id=user_id))
    if existing:
        return
    player = await session.scalar(select(Player).filter_by(user_id=user_id))
    prefs = await session.scalar(select(UserPreferences).filter_by(user_id=user_id))
    goalkeeper = prefs.goalkeeper if prefs else bool(player and player.goalkeeper)
    if player and player.game_role:
        goalkeeper = player.game_role == 'goalkeeper'
    places = (await session.scalars(select(Registration.goalkeeper).filter_by(training_id=game.id))).all()
    if len(places) >= game.max_participants:
        raise ValueError('Все места на игру заняты')
    if goalkeeper and sum(places) >= 2:
        raise ValueError('На игру уже записаны два вратаря')
    if not player:
        if not full_name:
            raise ValueError('Игрок не найден')
        player = Player(user_id=user_id, username=username, display_name=full_name,
                        first_registration=datetime.now(), total_registrations=0, goalkeeper=goalkeeper)
        session.add(player)
    player.last_registration = datetime.now()
    player.total_registrations += 1
    jersey = prefs.preferred_jersey_type if prefs else None
    position = prefs.preferred_position_type if prefs else None
    if player.game_role in ('forward', 'defender') and (not position or position.role != player.game_role):
        position = PositionType(player.game_role)
    session.add(Registration(
        training_id=game.id, user_id=user_id, username=player.username or username,
        display_name=(prefs and prefs.display_name) or player.display_name or full_name,
        goalkeeper=goalkeeper,
        position_type=None if goalkeeper else position,
        jersey_type=jersey if jersey and jersey.value in ('light', 'dark') else None,
    ))
    await session.execute(delete(TrainingDecline).filter_by(training_id=game.id, user_id=user_id))
