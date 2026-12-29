from datetime import datetime, timedelta

from .storage import read_poll_answers


def _answers(chat_id, user_id=None):
    for row in read_poll_answers(chat_id, user_id):
        if len(row) < 5 or row[0] != str(chat_id):
            continue
        try:
            option = int(row[2])
            raw = (row[3] or "").strip()
            timestamp = (None if raw.lower() in ("", "null") else
                         datetime.strptime(raw, "%Y-%m-%d %H:%M:%S"))
        except (ValueError, TypeError):
            continue
        if 0 <= option <= 5:
            yield row, option, timestamp


def get_poll_answers_by_chat(chat_id):
    answers_by_poll = {}
    for row, option, timestamp in _answers(chat_id):
        if not row[1].strip():
            continue
        answers_by_poll.setdefault(row[1], []).append((option, row[3]))
    return answers_by_poll


def _first_positive_answers(chat_id):
    first = {}
    for row, option, timestamp in _answers(chat_id):
        poll_id = row[1]
        if poll_id.strip() and timestamp is not None and option > 0 and (poll_id not in first or timestamp < first[poll_id][1]):
            first[poll_id] = (option, timestamp)
    return first.values()


def calculate_average_first_non_zero(chat_id):
    answers = _first_positive_answers(chat_id)
    if answers:
        return round(sum(option for option, _ in answers) / len(answers), 2)
    return None


def calculate_average_time_first_non_zero(chat_id):
    answers = _first_positive_answers(chat_id)
    if not answers:
        return None
    seconds = sum(t.hour * 3600 + t.minute * 60 + t.second for _, t in answers)
    return str(timedelta(seconds=seconds // len(answers)))


def _personal_answers(chat_id, user_id):
    if user_id is None or str(user_id) == "0":
        return
    for row, option, timestamp in _answers(chat_id, user_id):
        row_user_id = (row[5] or "").strip() if len(row) >= 6 else ""
        if row_user_id and row_user_id == str(user_id) and option > 0:
            yield option, timestamp


def calculate_average_option_for_user(chat_id, user_id, username=None):
    options = [option for option, _ in _personal_answers(chat_id, user_id)]
    if not options:
        return (None, None)
    return (sum(options) / len(options), len(options))


def last_5_krapula(chat_id):
    latest = None
    result = (None, None, None)
    for row, option, timestamp in _answers(chat_id):
        if timestamp is not None and option == 5 and (latest is None or timestamp >= latest):
            latest = timestamp
            user_id = int(row[5]) if len(row) > 5 and row[5] else None
            result = (row[3], row[4], user_id)
    return result


def calculate_score_streak(chat_id, user_id, username=None):
    dates = sorted({t.date() for _, t in _personal_answers(chat_id, user_id) if t is not None})
    if not dates:
        return (None, None)

    longest_streak = 1
    current_streak = 1
    best_segment = [dates[0]]
    current_segment = [dates[0]]

    for i in range(1, len(dates)):
        if (dates[i] - dates[i - 1]).days == 1:
            current_streak += 1
            current_segment.append(dates[i])
        else:
            if current_streak > longest_streak:
                longest_streak = current_streak
                best_segment = current_segment
            current_streak = 1
            current_segment = [dates[i]]

    if current_streak > longest_streak:
        longest_streak = current_streak
        best_segment = current_segment

    best_segment_str = [d.isoformat() for d in best_segment]

    return (longest_streak, best_segment_str)
