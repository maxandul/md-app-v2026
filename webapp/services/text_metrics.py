"""Count entered words without converting historical character counts."""
import re


def word_count(value):
    if not isinstance(value, str):
        return None
    return len(re.findall(r"[^\W_]+(?:[’'\-][^\W_]+)*", value, re.UNICODE))


def goal_word_count(goal):
    if not isinstance(goal, dict):
        return None
    values = [goal[key] for key in ('title', 'criteria', 'steps') if key in goal]
    if not values or any(not isinstance(v, str) for v in values):
        return None
    return word_count(' '.join(values))


def section_metrics(section):
    result = {}
    for source, target in (('narratives', 'word_counts'), ('assessments', 'assessment_word_counts')):
        values = section.get(source)
        if isinstance(values, dict):
            result[target] = {key: word_count(value) for key, value in values.items()}
    for group in ('performance_goals', 'development_goals'):
        if isinstance(section.get(group), list):
            result[group+'_word_counts'] = [goal_word_count(g) for g in section[group]]
    return result
