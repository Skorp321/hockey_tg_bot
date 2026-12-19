from .telegram_client import telegram_client
from telegram.request import HTTPXRequest
from telegram import Update, InlineKeyboardButton, InlineKeyboardMarkup
from telegram.ext import ContextTypes, CommandHandler, CallbackQueryHandler, Application
from telegram.error import NetworkError, TimedOut, BadRequest, Forbidden, RetryAfter
from datetime import datetime, timedelta
import logging
from time import monotonic
from sqlalchemy import func, select
from sqlalchemy.orm import selectinload
from ..models import JerseyType, PaymentReminderSchedule, Training, Registration, UserPreferences, Player, TeamAssignment
from ..config import Config
from ..database import session_scope
from ..game import confirm_game, decline_game, game_keyboard, game_roster, game_text
from ..models import TrainingDecline
from .weekly_posts import send_weekly_training_post

# Настройка логирования
logging.basicConfig(level=logging.INFO)
logger = logging.getLogger(__name__)

def escape_markdown(text):
    """Экранирует специальные символы Markdown"""
    if not text:
        return text
    # Экранируем специальные символы для обычного Markdown (parse_mode='Markdown')
    # Для обычного Markdown нужно экранировать: _ * [ `
    special_chars = ['_', '*', '[', '`']
    for char in special_chars:
        text = text.replace(char, '\\' + char)
    return text

def handle_telegram_errors(func):
    """Декоратор для обработки ошибок Telegram API"""
    async def wrapper(update: Update, context: ContextTypes.DEFAULT_TYPE):
        try:
            return await func(update, context)
        except NetworkError as e:
            logger.error(f"Сетевая ошибка в {func.__name__}: {e}")
            try:
                if update.callback_query:
                    await update.callback_query.answer("⚠️ Проблемы с сетью. Попробуйте позже.")
                elif update.message:
                    await update.message.reply_text("⚠️ Проблемы с сетью. Попробуйте позже.")
            except:
                pass
        except TimedOut as e:
            logger.error(f"Таймаут в {func.__name__}: {e}")
            try:
                if update.callback_query:
                    await update.callback_query.answer("⏰ Превышено время ожидания. Попробуйте позже.")
                elif update.message:
                    await update.message.reply_text("⏰ Превышено время ожидания. Попробуйте позже.")
            except:
                pass
        except BadRequest as e:
            logger.error(f"Некорректный запрос в {func.__name__}: {e}")
            try:
                if update.callback_query:
                    await update.callback_query.answer("❌ Ошибка запроса. Попробуйте позже.")
                elif update.message:
                    await update.message.reply_text("❌ Ошибка запроса. Попробуйте позже.")
            except:
                pass
        except Exception as e:
            logger.error(f"Неожиданная ошибка в {func.__name__}: {e}")
            try:
                if update.callback_query:
                    await update.callback_query.answer("❌ Произошла ошибка. Попробуйте позже.")
                elif update.message:
                    await update.message.reply_text("❌ Произошла ошибка. Попробуйте позже.")
            except:
                pass
    return wrapper

def get_standard_keyboard():
    """Создает стандартную клавиатуру с основными кнопками (без записи на тренировки)"""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Показать расписание", callback_data='schedule')],
        [InlineKeyboardButton("Мои записи", callback_data='my_registrations')]
    ])

def get_info_keyboard():
    """Создает клавиатуру только с информационными кнопками (без записи)"""
    return InlineKeyboardMarkup([
        [InlineKeyboardButton("Показать расписание", callback_data='schedule')],
        [InlineKeyboardButton("Мои записи", callback_data='my_registrations')]
    ])

async def update_temporary_user_id(session, real_user_id, username):
    """
    Обновляет временный user_id на реальный, когда пользователь впервые взаимодействует с ботом.
    Временные user_id - это отрицательные числа, созданные на основе hash от username.
    """
    if not username:
        return

    try:
        # Ищем игрока с таким же username и отрицательным (временным) user_id
        temp_player = (await session.execute(
            select(Player)
            .where(func.lower(Player.username) == username.lower())
            .where(Player.user_id < 0)
        )).scalars().first()

        if temp_player:
            logger.info(f"Найден временный игрок с username={username}, обновляем user_id с {temp_player.user_id} на {real_user_id}")

            # Обновляем все регистрации этого игрока
            registrations = (await session.execute(
                select(Registration).filter_by(user_id=temp_player.user_id)
            )).scalars().all()

            for reg in registrations:
                reg.user_id = real_user_id
                logger.info(f"Обновлена регистрация {reg.id} на тренировку {reg.training_id}")

            for refusal in await session.scalars(select(TrainingDecline).filter_by(user_id=temp_player.user_id)):
                refusal.user_id = real_user_id

            # Обновляем предпочтения пользователя, если есть
            temp_prefs = (await session.execute(
                select(UserPreferences).filter_by(user_id=temp_player.user_id)
            )).scalars().first()

            if temp_prefs:
                # Проверяем, нет ли уже предпочтений с реальным user_id
                real_prefs = (await session.execute(
                    select(UserPreferences).filter_by(user_id=real_user_id)
                )).scalars().first()

                if not real_prefs:
                    temp_prefs.user_id = real_user_id
                else:
                    # Если есть, удаляем временные предпочтения
                    await session.delete(temp_prefs)

            # Проверяем, нет ли уже игрока с реальным user_id
            real_player = (await session.execute(
                select(Player).filter_by(user_id=real_user_id)
            )).scalars().first()

            if not real_player:
                # Обновляем user_id временного игрока
                temp_player.user_id = real_user_id
            else:
                # Если есть, объединяем данные и удаляем временного игрока
                if temp_player.game_order is not None:
                    real_player.game_order = temp_player.game_order
                    real_player.game_name = temp_player.game_name
                    real_player.game_role = temp_player.game_role
                real_player.total_registrations += temp_player.total_registrations
                if temp_player.first_registration < real_player.first_registration:
                    real_player.first_registration = temp_player.first_registration
                await session.delete(temp_player)

            await session.commit()
            logger.info(f"Успешно обновлен user_id для игрока {username}")

    except Exception as e:
        logger.error(f"Ошибка при обновлении временного user_id: {e}")
        await session.rollback()

@handle_telegram_errors
async def start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    # Обновляем временный user_id на реальный, если необходимо
    user_id = update.effective_user.id
    username = update.effective_user.username
    if username:
        async with session_scope() as session:
            await update_temporary_user_id(session, user_id, username)

    reply_markup = get_standard_keyboard()
    await update.message.reply_text(
        'Добро пожаловать! Выберите действие:',
        reply_markup=reply_markup
    )

@handle_telegram_errors
async def register_training(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id
    username = update.effective_user.username

    async with session_scope() as session:
        # Обновляем временный user_id на реальный, если необходимо
        if username:
            await update_temporary_user_id(session, user_id, username)

        # Извлекаем ID тренировки из callback_data (формат: register_123)
        training_id = int(query.data.split('_')[1])

        # Получаем выбранную тренировку
        training = (await session.execute(
            select(Training)
            .where(Training.id == training_id)
            .where(Training.date_time > datetime.now())
        )).scalars().first()

        if not training:
            await query.answer("Тренировка не найдена или уже прошла")
            return

        if training.event_type == 'game':
            if update.effective_chat.type != 'private':
                await query.answer('Откройте расписание в личном чате бота')
                return
            await query.answer()
            await query.message.reply_text(
                game_text(training, await game_roster(session, training)),
                reply_markup=game_keyboard(training.id),
            )
            return

        # Проверяем, не записан ли уже пользователь
        existing_reg = (await session.execute(
            select(Registration).filter_by(training_id=training.id, user_id=user_id)
        )).scalars().first()

        if existing_reg:
            await query.answer("Вы уже записаны на эту тренировку")
            return

        # Проверяем количество участников
        participants_count = (await session.execute(
            select(func.count())
            .select_from(Registration)
            .where(Registration.training_id == training.id)
        )).scalar_one()

        if participants_count >= training.max_participants:
            await query.answer("К сожалению, все места уже заняты")
            return

        # Получаем предпочтения пользователя
        user_prefs = (await session.execute(
            select(UserPreferences).filter_by(user_id=user_id)
        )).scalars().first()

        # Создаем новую запись с предпочтениями пользователя
        # Используем display_name из предпочтений, если есть, иначе username
        display_name = user_prefs.display_name if user_prefs and user_prefs.display_name else None
        username = update.effective_user.username or "Без имени"

        jersey = user_prefs.preferred_jersey_type if user_prefs else None
        registration = Registration(
            training_id=training.id,
            user_id=user_id,
            username=username,
            display_name=display_name,
            registered_at=datetime.now(),
            jersey_type=jersey if jersey in (JerseyType.LIGHT, JerseyType.DARK) else None,
            position_type=user_prefs.preferred_position_type if user_prefs and not user_prefs.goalkeeper else None,
            goalkeeper=user_prefs.goalkeeper if user_prefs else False
        )

        try:
            session.add(registration)

            # Обновляем или создаем запись в таблице players
            existing_player = (await session.execute(
                select(Player).filter_by(user_id=user_id)
            )).scalars().first()
            if existing_player:
                # Обновляем существующего игрока
                existing_player.last_registration = datetime.now()
                existing_player.total_registrations += 1
                if display_name:
                    existing_player.display_name = display_name
                existing_player.goalkeeper = user_prefs.goalkeeper if user_prefs else False
            else:
                # Создаем нового игрока
                new_player = Player(
                    user_id=user_id,
                    username=username,
                    display_name=display_name,
                    goalkeeper=user_prefs.goalkeeper if user_prefs else False,
                    first_registration=datetime.now(),
                    last_registration=datetime.now(),
                    total_registrations=1
                )
                session.add(new_player)

            await session.commit()
            event = "игру" if training.event_type == "game" else "тренировку"
            await query.answer(f"Вы успешно записались на {event}!")

            # Отправляем сообщение с подтверждением и деталями
            message = f"✅ Вы записаны на {event}:\n"
            message += f"📅 {training.date_time.strftime('%d.%m.%Y %H:%M')}\n"
            message += f"👥 Участников: {participants_count + 1}/{training.max_participants}"

            reply_markup = get_standard_keyboard()
            await query.message.reply_text(message, reply_markup=reply_markup)
        except Exception as e:
            await session.rollback()
            print(f"Error during registration: {e}")
            await query.answer("Произошла ошибка при записи. Попробуйте позже.")

@handle_telegram_errors
async def answer_game(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user = update.effective_user
    if update.effective_chat.type != 'private':
        await query.answer('Ответьте в личном чате бота')
        return
    _, answer, game_id = query.data.split('_')
    async with session_scope() as session:
        if user.username:
            await update_temporary_user_id(session, user.id, user.username)
        game = await session.get(Training, int(game_id), with_for_update=True)
        if not game or game.event_type != 'game' or game.date_time <= datetime.now():
            await query.answer('Игра уже началась или удалена')
            return
        listed = await session.scalar(select(Player.id).filter_by(user_id=user.id).where(Player.game_order.is_not(None)))
        if not listed:
            invited = await session.scalar(select(Registration.id).filter_by(training_id=game.id, user_id=user.id))
            declined = await session.get(TrainingDecline, (game.id, user.id))
            if not invited and not declined and await session.scalar(select(Player.id).where(Player.game_order.is_not(None))):
                await query.answer('Попросите администратора привязать ваш Telegram к фамилии или добавить вас на игру.', show_alert=True)
                return
        if answer == 'yes':
            try:
                await confirm_game(session, game, user.id, user.username, user.full_name)
            except ValueError as error:
                await query.answer(str(error))
                return
        else:
            await decline_game(session, game.id, user.id, user.full_name)
        await session.commit()
        message = game_text(game, await game_roster(session, game))

    await query.answer('Буду на игре (+)' if answer == 'yes' else 'Не могу присутствовать (-)')
    if message != query.message.text:
        try:
            await query.edit_message_text(message, reply_markup=game_keyboard(game.id))
        except BadRequest as error:
            if 'message is not modified' not in str(error).lower():
                await query.message.reply_text(message, reply_markup=game_keyboard(game.id))
    if answer == 'yes':
        await query.message.reply_text('Выберите действие:', reply_markup=get_standard_keyboard())


@handle_telegram_errors
async def show_schedule(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    async with session_scope() as session:
        # Обновляем временный user_id на реальный, если необходимо
        user_id = update.effective_user.id
        username = update.effective_user.username
        if username:
            await update_temporary_user_id(session, user_id, username)

        events = (await session.execute(
            select(Training, func.count(Registration.id))
            .outerjoin(Registration)
            .where(Training.date_time > datetime.now())
            .group_by(Training.id)
            .order_by(Training.date_time, Training.id)
        )).all()

    if not events:
        await query.answer("Нет запланированных событий")
        await query.message.reply_text(
            "Пока нет предстоящих тренировок и игр", reply_markup=get_standard_keyboard()
        )
        return

    await query.answer()
    # Разбиваем длинное расписание, чтобы кнопки оставались рядом со своими датами.
    page_size = 20
    for start_index in range(0, len(events), page_size):
        lines = ["📅 Расписание тренировок и игр"]
        keyboard = []
        for event, count in events[start_index:start_index + page_size]:
            places = f"{count}/{event.max_participants}"
            lines.append(f"{event.event_name} · {event.date_time:%d.%m.%Y %H:%M}\n👥 Участников: {places}")
            label = f"{event.event_name} · {event.date_time:%d.%m %H:%M} ({places})"
            keyboard.append([InlineKeyboardButton(label, callback_data=f'register_{event.id}')])
        keyboard.append([InlineKeyboardButton("🔙 Вернуться в меню", callback_data='start')])
        await query.message.reply_text("\n\n".join(lines), reply_markup=InlineKeyboardMarkup(keyboard))


@handle_telegram_errors
async def show_my_registrations(update: Update, context: ContextTypes.DEFAULT_TYPE):
    await send_registrations(update, acknowledge=True)


async def send_registrations(update: Update, *, acknowledge: bool):
    query = update.callback_query
    user_id = update.effective_user.id
    username = update.effective_user.username

    async with session_scope() as session:
        # Обновляем временный user_id на реальный, если необходимо
        if username:
            await update_temporary_user_id(session, user_id, username)

        # Получаем предстоящие тренировки
        upcoming_registrations = (await session.execute(
            select(Registration)
            .join(Training)
            .options(selectinload(Registration.training))
            .where(Registration.user_id == user_id)
            .where(Training.date_time > datetime.now())
            .order_by(Training.date_time)
        )).scalars().all()

        # Получаем прошедшие неоплаченные тренировки (только для не-вратарей)
        past_unpaid_registrations = (await session.execute(
            select(Registration)
            .join(Training)
            .options(selectinload(Registration.training))
            .where(Registration.user_id == user_id)
            .where(Training.date_time <= datetime.now())
            .where(Registration.paid.is_(False))
            .where(Registration.goalkeeper.is_(False))
            .order_by(Training.date_time)
        )).scalars().all()

        # Объединяем списки
        registrations = list(upcoming_registrations) + list(past_unpaid_registrations)

        if not registrations:
            if acknowledge:
                await query.answer("У вас нет активных записей")
            message = "У вас нет активных записей на тренировки"
            reply_markup = get_standard_keyboard()
            await query.message.reply_text(message, reply_markup=reply_markup)
            return

        # Формируем сообщение со списком записей
        message = "🎯 Ваши записи:\n\n"

        for i, reg in enumerate(registrations, 1):
            message += f"{i}. 📅 {reg.training.event_name} · {reg.training.date_time.strftime('%d.%m.%Y %H:%M')}\n"

            # Получаем статус team_assigned из таблицы TeamAssignment
            team_assignment = (await session.execute(
                select(TeamAssignment).filter_by(training_id=reg.training_id, user_id=reg.user_id)
            )).scalars().first()
            team_assigned = team_assignment.team_assigned if team_assignment else False

            # Если команда назначена, показываем полную информацию
            if team_assigned:
                # Добавляем информацию о выбранной футболке
                jersey_emojis = {
                    'light': '⚪',
                    'dark': '⚫',
                    'blue': '🔵',
                    'yellow': '🟡'
                }
                if reg.jersey_type:
                    jersey_info = jersey_emojis.get(reg.jersey_type.value, '👕')
                    message += f"   👕 {jersey_info}"
                else:
                    message += f"   👕 Футболка не выбрана"

                # Добавляем информацию об амплуа для полевых игроков
                if not reg.goalkeeper and reg.position_type:
                    if reg.position_type.role == 'forward':
                        position_info = " - Нап"
                    else:
                        position_info = " - Зщ"
                    message += f"{position_info}"

                message += "\n"
            else:
                message += f"   👕 Команда не назначена\n"

            # Добавляем информацию об оплате (только для не-вратарей)
            if not reg.goalkeeper:
                if reg.paid:
                    message += f"   💰 Оплачено ✅\n"
                else:
                    message += f"   💰 Не оплачено ❌\n"
            else:
                message += f"   🥅 Вратарь\n"

            message += "\n"

        # Создаем компактную клавиатуру с общими действиями
        keyboard = []

        # Если есть неоплаченные записи (не вратари), добавляем кнопку оплаты
        unpaid_registrations = [reg for reg in registrations if not reg.paid and not reg.goalkeeper]
        if unpaid_registrations:
            keyboard.append([InlineKeyboardButton("💰 Оплатил", callback_data='mark_payment')])

        # Кнопка отмены записи (показываем только если есть предстоящие тренировки)
        if upcoming_registrations:
            keyboard.append([InlineKeyboardButton("❌ Отменить запись", callback_data='cancel_registration')])

    # Добавляем кнопку просмотра участников и возврата в главное меню
    keyboard.append([InlineKeyboardButton("👥 Посмотреть участников", callback_data='view_participants')])
    keyboard.append([InlineKeyboardButton("🔙 Вернуться в меню", callback_data='start')])
    reply_markup = InlineKeyboardMarkup(keyboard)

    if acknowledge:
        await query.answer()
    await query.message.reply_text(message, reply_markup=reply_markup)

async def mark_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id

    # Извлекаем ID регистрации из callback_data
    registration_id = int(query.data.split('_')[1])

    async with session_scope() as session:
        # Находим регистрацию
        registration = (await session.execute(
            select(Registration).filter_by(id=registration_id, user_id=user_id, goalkeeper=False)
        )).scalars().first()

        if not registration:
            await query.answer("Регистрация не найдена")
            return

        # Проверяем, что пользователь не оплатил уже
        if registration.paid:
            await query.answer("Вы уже отметили оплату для этой тренировки")
            return

        # Отмечаем как оплаченную
        registration.paid = True
        await session.commit()

        await query.answer("✅ Оплата отмечена!")

    await send_registrations(update, acknowledge=False)

async def view_training_participants(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query

    async with session_scope() as session:
        # Получаем все предстоящие тренировки
        trainings = (await session.execute(
            select(Training)
            .options(selectinload(Training.registrations))
            .where(Training.date_time > datetime.now())
            .order_by(Training.date_time)
        )).scalars().all()

        if not trainings:
            await query.answer("Нет предстоящих тренировок")
            message = "Нет предстоящих тренировок"
            reply_markup = get_standard_keyboard()
            await query.message.reply_text(message, reply_markup=reply_markup)
            return

        # Формируем сообщение со списком участников для каждой тренировки
        message = "👥 *Участники тренировок:*\n\n"

        for training in trainings:
            message += f"📅 *{training.date_time.strftime('%d.%m.%Y %H:%M')}*\n"
            message += f"👥 Участников: {len(training.registrations)}/{training.max_participants}\n\n"

            if not training.registrations:
                message += "Пока никто не записался\n\n"
                continue

            # Сортируем участников: сначала вратари, потом игроки по майкам
            goalkeepers = []
            light_players = []
            dark_players = []
            blue_players = []
            yellow_players = []
            unassigned = []

            jersey_emojis = {
                'light': '⚪',
                'dark': '⚫',
                'blue': '🔵',
                'yellow': '🟡'
            }

            for reg in training.registrations:
                display_name = reg.display_name or reg.username or 'Без имени'

                # Получаем статус team_assigned из таблицы TeamAssignment
                team_assignment = (await session.execute(
                    select(TeamAssignment).filter_by(training_id=training.id, user_id=reg.user_id)
                )).scalars().first()
                team_assigned = team_assignment.team_assigned if team_assignment else False

                if reg.goalkeeper:
                    goalkeepers.append((display_name, reg.jersey_type, reg.paid))
                elif team_assigned and reg.jersey_type and reg.position_type:
                    # Добавляем информацию об амплуа для полевых игроков
                    position_info = ""
                    if reg.position_type:
                        if reg.position_type.role == 'forward':
                            position_info = " - Нап"
                        else:
                            position_info = " - Зщ"

                    if reg.jersey_type.value == 'light':
                        light_players.append((display_name, reg.paid, position_info))
                    elif reg.jersey_type.value == 'dark':
                        dark_players.append((display_name, reg.paid, position_info))
                    elif reg.jersey_type.value == 'blue':
                        blue_players.append((display_name, reg.paid, position_info))
                    elif reg.jersey_type.value == 'yellow':
                        yellow_players.append((display_name, reg.paid, position_info))
                    else:
                        unassigned.append((display_name, reg.paid))
                else:
                    unassigned.append((display_name, reg.paid))

            # Выводим вратарей
            if goalkeepers:
                message += "🥅 *Вратари:*\n"
                for name, jersey_type, paid in goalkeepers:
                    jersey_emoji = jersey_emojis.get(jersey_type.value, '👕') if jersey_type else '👕'
                    message += f"• {escape_markdown(name)} {jersey_emoji}\n"
                message += "\n"

            # Выводим игроков по цветам маек
            if light_players:
                message += "⚪ *Белые:*\n"
                for name, paid, position_info in light_players:
                    message += f"• {escape_markdown(name)}{position_info}\n"
                message += "\n"

            if dark_players:
                message += "⚫ *Черные:*\n"
                for name, paid, position_info in dark_players:
                    message += f"• {escape_markdown(name)}{position_info}\n"
                message += "\n"

            if blue_players:
                message += "🔵 *Синие:*\n"
                for name, paid, position_info in blue_players:
                    message += f"• {escape_markdown(name)}{position_info}\n"
                message += "\n"

            if yellow_players:
                message += "🟡 *Желтые:*\n"
                for name, paid, position_info in yellow_players:
                    message += f"• {escape_markdown(name)}{position_info}\n"
                message += "\n"

            # Выводим нераспределенных участников
            if unassigned:
                message += "❓ *Нераспределенные:*\n"
                for name, paid in unassigned:
                    message += f"• {escape_markdown(name)}\n"
                message += "\n"

            message += "━━━━━━━━━━━━━━━\n\n"

    # Создаем клавиатуру с кнопкой возврата
    keyboard = [
        [InlineKeyboardButton("🔙 Вернуться в меню", callback_data='start')]
    ]
    reply_markup = InlineKeyboardMarkup(keyboard)

    await query.answer()
    await query.message.reply_text(message, reply_markup=reply_markup, parse_mode='Markdown')

async def cancel_registration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    user_id = update.effective_user.id

    # Получаем ID регистрации из callback_data
    reg_id = int(query.data.split('_')[1])

    async with session_scope() as session:
        # Находим и удаляем регистрацию
        registration = (await session.execute(
            select(Registration).join(Training).where(
                Registration.id == reg_id,
                Registration.user_id == user_id,
                Training.date_time > datetime.now(),
            )
        )).scalars().first()

        if registration:
            # Сохраняем display_name в UserPreferences перед удалением регистрации
            if registration.display_name:
                user_prefs = (await session.execute(
                    select(UserPreferences).filter_by(user_id=user_id)
                )).scalars().first()
                if not user_prefs:
                    user_prefs = UserPreferences(user_id=user_id)
                    session.add(user_prefs)
                user_prefs.display_name = registration.display_name

            game = await session.get(Training, registration.training_id)
            if game.event_type == 'game':
                await decline_game(session, game.id, user_id, update.effective_user.full_name)
            else:
                await session.delete(registration)
            await session.commit()
            await query.answer("Запись отменена")
            message = "Ваша запись успешно отменена"
            reply_markup = get_standard_keyboard()
            await query.message.reply_text(message, reply_markup=reply_markup)
        else:
            await query.answer("Запись не найдена")

async def view_participants(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда для просмотра участников ближайшей тренировки"""
    async with session_scope() as session:
        # Получаем ближайшую тренировку
        training = (await session.execute(
            select(Training)
            .where(Training.date_time > datetime.now())
            .order_by(Training.date_time)
        )).scalars().first()

        if not training:
            message = "Нет запланированных тренировок."
            reply_markup = get_standard_keyboard()
            await update.message.reply_text(message, reply_markup=reply_markup)
            return

        # Получаем список участников
        registrations = (await session.execute(
            select(Registration).filter_by(training_id=training.id)
        )).scalars().all()

        # Формируем сообщение
        message = f"📅 Тренировка {training.date_time.strftime('%d.%m.%Y %H:%M')}\n"
        message += f"👥 Участники ({len(registrations)}/{training.max_participants}):\n\n"

        if registrations:
            for i, reg in enumerate(registrations, 1):
                # Используем display_name если есть, иначе username
                display_name = reg.display_name or reg.username or "Без имени"

                # Получаем статус team_assigned из таблицы TeamAssignment
                team_assignment = (await session.execute(
                    select(TeamAssignment).filter_by(training_id=training.id, user_id=reg.user_id)
                )).scalars().first()
                team_assigned = team_assignment.team_assigned if team_assignment else False

                # Если команда назначена, показываем полную информацию
                if team_assigned:
                    # Добавляем информацию о выбранной футболке
                    jersey_emojis = {
                        'light': '⚪',
                        'dark': '⚫',
                        'blue': '🔵',
                        'yellow': '🟡'
                    }
                    if reg.jersey_type:
                        jersey_info = jersey_emojis.get(reg.jersey_type.value, '👕')
                        message += f"{i}. {display_name} {jersey_info}"
                    else:
                        message += f"{i}. {display_name}"

                    # Добавляем информацию об амплуа для полевых игроков
                    if not reg.goalkeeper and reg.position_type:
                        if reg.position_type.role == 'forward':
                            position_info = " - Нап"
                        else:
                            position_info = " - Зщ"
                        message += f"{position_info}"

                    message += "\n"
                else:
                    # Если команда не назначена, показываем только фамилию
                    # Извлекаем фамилию из полного имени (последнее слово)
                    surname = display_name.split()[-1] if display_name else "Без имени"
                    message += f"{i}. {surname}\n"
        else:
            message += "Пока никто не записался"

    reply_markup = get_info_keyboard()
    await update.message.reply_text(message, reply_markup=reply_markup)

async def show_commands(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Показывает список доступных команд"""
    user_id = update.effective_user.id

    # Базовые команды для всех пользователей
    commands = """
📋 Доступные команды:

/start - Начать работу с ботом
/commands - Показать список команд
/participants - Просмотр списка участников ближайшей тренировки
"""

    # Дополнительные команды для администраторов
    if user_id in Config.ADMIN_IDS:
        admin_commands = """
👑 Команды администратора:

/test_weekly_post - Отправить тестовый еженедельный пост
"""
        commands += admin_commands

    reply_markup = get_standard_keyboard()
    await update.message.reply_text(commands, reply_markup=reply_markup)

@handle_telegram_errors
async def test_weekly_post(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Команда для тестирования еженедельного поста (только для администраторов)"""
    user_id = update.effective_user.id

    if user_id not in Config.ADMIN_IDS:
        await update.message.reply_text("❌ У вас нет прав для выполнения этой команды")
        return

    try:
        # Отправляем тестовый пост
        success = await send_weekly_training_post(context.bot)

        if success:
            await update.message.reply_text("✅ Тестовый еженедельный пост успешно отправлен!")
        else:
            await update.message.reply_text("❌ Не удалось отправить тестовый пост. Проверьте настройки CHANNEL_ID и права бота.")

    except Exception as e:
        logger.error(f"Ошибка при отправке тестового поста: {e}")
        await update.message.reply_text(f"❌ Ошибка при отправке тестового поста: {e}")

# Добавим новый обработчик для возврата в главное меню
async def return_to_start(update: Update, context: ContextTypes.DEFAULT_TYPE):
    query = update.callback_query
    reply_markup = get_standard_keyboard()
    await query.answer()
    await query.message.reply_text('Выберите действие:', reply_markup=reply_markup)

# Больше таймаута long polling с учётом подключения и паузы повторной попытки.
POLLING_GRACE = 120


class TelegramRequest(HTTPXRequest):
    """Сохраняем рабочие соединения и повторяем только установку соединения."""

    polling_confirmed = False

    polling_deadline = 0.0

    async def post(self, url, *args, **kwargs):
        if not url.endswith('/getUpdates'):
            return await super().post(url, *args, **kwargs)

        # Учитываем и неудачные попытки, пока Updater сам повторяет запросы.
        self.polling_deadline = monotonic() + POLLING_GRACE
        try:
            result = await super().post(url, *args, **kwargs)
        except RetryAfter as error:
            self.polling_deadline = monotonic() + error.retry_after + POLLING_GRACE
            raise
        if not self.polling_confirmed:
            self.polling_confirmed = True
            logger.info("Telegram подтвердил получение обновлений (getUpdates HTTP 200)")
        return result

    def _build_client(self):
        return telegram_client(
            timeout=self._client_kwargs["timeout"],
            limits=self._client_kwargs["limits"],
            retries=3,
        )


async def stop_bot(application):
    if application.updater.running:
        await application.updater.stop()
    if application.running:
        await application.stop()
    await application.shutdown()


def build_application():
    # Общий пул позволяет использовать соединение getMe и для получения обновлений.
    request = TelegramRequest(connection_pool_size=16, connect_timeout=3)
    application = (
        Application.builder()
        .token(Config.TELEGRAM_TOKEN)
        .request(request)
        .get_updates_request(request)
        .build()
    )

    # Добавляем обработчики
    application.add_handler(CommandHandler("start", start))
    application.add_handler(CommandHandler("commands", show_commands))
    application.add_handler(CommandHandler("participants", view_participants))
    application.add_handler(CommandHandler("test_weekly_post", test_weekly_post))
    application.add_handler(CallbackQueryHandler(answer_game, pattern=r"^game_(yes|no)_\d+$"))
    application.add_handler(CallbackQueryHandler(register_training, pattern=r"^register_\d+$"))
    application.add_handler(CallbackQueryHandler(show_schedule, pattern="^schedule$"))
    application.add_handler(CallbackQueryHandler(show_my_registrations, pattern="^my_registrations$"))
    application.add_handler(CallbackQueryHandler(cancel_registration, pattern=r"^cancel_\d+$"))
    application.add_handler(CallbackQueryHandler(mark_payment, pattern=r"^pay_\d+$"))
    application.add_handler(CallbackQueryHandler(handle_mark_payment, pattern="^mark_payment$"))
    application.add_handler(CallbackQueryHandler(handle_cancel_registration, pattern="^cancel_registration$"))
    application.add_handler(CallbackQueryHandler(view_training_participants, pattern="^view_participants$"))
    application.add_handler(CallbackQueryHandler(return_to_start, pattern="^start$"))

    return application


async def ensure_polling(application):
    """Перезапускаем только опрос, сохраняя очередь и единственный планировщик."""
    request = application.bot.request
    if application.updater.running:
        if monotonic() < request.polling_deadline:
            return
        logger.warning("Нет новых запросов getUpdates, перезапускаем опрос Telegram")
        await application.updater.stop()

    request.polling_confirmed = False
    request.polling_deadline = monotonic() + POLLING_GRACE
    await application.updater.start_polling(
        drop_pending_updates=False,
        allowed_updates=['message', 'callback_query'],
        bootstrap_retries=0,
        connect_timeout=3,
        read_timeout=15,
        poll_interval=0.25,
    )


async def start_bot():
    application = build_application()
    try:
        await application.initialize()
        await application.start()
        await ensure_polling(application)
        logger.info("Запущен приём обновлений @%s", application.bot.username)
        from .message_scheduler import start_message_scheduler
        await start_message_scheduler(application.bot)
        return application
    except BaseException:
        await stop_bot(application)
        await application.bot.request.shutdown()
        raise


# Обработчики для новых кнопок
async def handle_mark_payment(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик кнопки 'Оплатил'"""
    query = update.callback_query
    user_id = update.effective_user.id

    async with session_scope() as session:
        # Получаем все неоплаченные регистрации пользователя (исключая вратарей)
        unpaid_registrations = (await session.execute(
            select(Registration)
            .join(Training)
            .options(selectinload(Registration.training))
            .where(Registration.user_id == user_id)
            .where(Registration.paid.is_(False))
            .where(Registration.goalkeeper.is_(False))
            .order_by(Training.date_time)
        )).scalars().all()

        if not unpaid_registrations:
            await query.answer("У вас нет неоплаченных записей")
            return

        # Отмечаем самую раннюю по дате неоплаченную тренировку
        earliest_registration = unpaid_registrations[0]
        earliest_registration.paid = True
        await session.commit()

        training_date = earliest_registration.training.date_time.strftime('%d.%m.%Y %H:%M')
        await query.answer(f"✅ Оплата за {training_date} отмечена!")

    await send_registrations(update, acknowledge=False)

async def handle_cancel_registration(update: Update, context: ContextTypes.DEFAULT_TYPE):
    """Обработчик кнопки 'Отменить запись'"""
    query = update.callback_query
    user_id = update.effective_user.id

    async with session_scope() as session:
        # Получаем все активные регистрации пользователя
        active_registrations = (await session.execute(
            select(Registration)
            .join(Training)
            .options(selectinload(Registration.training))
            .where(Registration.user_id == user_id)
            .where(Training.date_time > datetime.now())
            .order_by(Training.date_time)
        )).scalars().all()

        if not active_registrations:
            await query.answer("У вас нет активных записей")
            return

        # Если только одна запись, отменяем её сразу
        if len(active_registrations) == 1:
            registration = active_registrations[0]
            if registration.training.event_type == 'game':
                await decline_game(session, registration.training_id, user_id, update.effective_user.full_name)
            else:
                await session.delete(registration)
            await session.commit()
            await query.answer("✅ Запись отменена!")
            single_cancelled = True
        else:
            single_cancelled = False
            # Если несколько записей, показываем список для выбора
            message = "❌ Выберите запись для отмены:\n\n"
            keyboard = []

            for i, reg in enumerate(active_registrations, 1):
                message += f"{i}. 📅 {reg.training.event_name} · {reg.training.date_time.strftime('%d.%m.%Y %H:%M')}\n"
                keyboard.append([InlineKeyboardButton(
                    f"❌ Отменить {reg.training.date_time.strftime('%d.%m %H:%M')}",
                    callback_data=f'cancel_{reg.id}'
                )])

    if single_cancelled:
        await send_registrations(update, acknowledge=False)
        return

    keyboard.append([InlineKeyboardButton("🔙 Назад", callback_data='my_registrations')])
    reply_markup = InlineKeyboardMarkup(keyboard)

    await query.answer()
    await query.message.reply_text(message, reply_markup=reply_markup)

TRAINING_DURATION = timedelta(minutes=90)
REMINDER_INTERVAL = timedelta(hours=1)
BEFORE_TRAINING = (timedelta(hours=3), timedelta(minutes=90), timedelta(minutes=30))


def payment_reminder_due(start, registered_at, last_sent, now):
    """Допускаем небольшую задержку опроса или повтор после сетевой ошибки."""
    if now < start:
        for offset in BEFORE_TRAINING:
            due = start - offset
            if due <= now < due + timedelta(minutes=5):
                return registered_at <= due and (last_sent is None or last_sent < due)
        return False

    end = start + TRAINING_DURATION
    return now >= max(end, last_sent or end) + REMINDER_INTERVAL


async def send_payment_reminder(session, registration: Registration, training: Training, bot):
    name = registration.display_name or registration.username or 'Участник'
    date = training.date_time.strftime('%d.%m.%Y в %H:%M')
    status = 'Начало тренировки' if datetime.now() < training.date_time else 'Прошедшая тренировка'
    message = (
        f"💳 *Напоминание об оплате*\n\n"
        f"Привет, {escape_markdown(name)}!\n\n"
        f"📅 {status}: {date}\n"
        "Оплата пока не отмечена. После оплаты нажмите кнопку ниже."
    )
    keyboard = InlineKeyboardMarkup([
        [InlineKeyboardButton('✅ Оплатил тренировку', callback_data=f'pay_{registration.id}')],
        [InlineKeyboardButton('📋 Мои записи', callback_data='my_registrations')],
    ])
    sent = False
    try:
        await bot.send_message(
            chat_id=registration.user_id,
            text=message,
            parse_mode='Markdown',
            reply_markup=keyboard,
        )
        sent = True
    except (Forbidden, BadRequest) as error:
        # Не повторяем запрос к недоступному чату на каждом опросе.
        logger.warning("Напоминание для записи %s отклонено: %s", registration.id, error)
    except NetworkError:
        logger.warning("Ошибка сети при отправке напоминания для записи %s", registration.id)
        return False

    registration.last_payment_reminder = datetime.now()
    await session.commit()
    return sent


async def check_payment_reminders(bot):
    now = datetime.now()
    starts_at = select(PaymentReminderSchedule.starts_at).where(
        PaymentReminderSchedule.id == 1
    ).scalar_subquery()
    unpaid = (
        Registration.paid.is_(False),
        Registration.goalkeeper.is_(False),
        Registration.user_id > 0,  # Отрицательные ID временные, до привязки Telegram.
        Training.date_time >= starts_at,
        Training.date_time <= now + BEFORE_TRAINING[0],
    )
    async with session_scope() as session:
        candidates = await session.execute(
            select(Registration.id, Training.date_time, Registration.registered_at,
                   Registration.last_payment_reminder)
            .join(Training).where(*unpaid)
            .order_by(Training.date_time.desc())
        )
        due_ids = [
            reg_id for reg_id, start, registered, last in candidates
            if payment_reminder_due(start, registered, last, now)
        ]

    sent = 0
    for reg_id in due_ids:
        try:
            # Перепроверяем оплату и блокируем только одну запись на время отправки.
            async with session_scope() as session:
                row = (await session.execute(
                    select(Registration, Training).join(Training)
                    .where(Registration.id == reg_id, *unpaid)
                    .with_for_update(of=Registration, skip_locked=True)
                )).first()
                if row is None:
                    continue
                registration, training = row
                if payment_reminder_due(training.date_time, registration.registered_at,
                                        registration.last_payment_reminder, datetime.now()):
                    if await send_payment_reminder(session, registration, training, bot):
                        sent += 1
        except Exception:
            logger.exception("Ошибка отправки напоминания для записи %s", reg_id)
    return sent
