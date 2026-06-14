from django import template


register = template.Library()


@register.filter
def duration_label(seconds):
    if seconds is None:
        return ""
    try:
        total_seconds = int(seconds)
    except (TypeError, ValueError):
        return ""

    if total_seconds < 0:
        return ""

    hours, remainder = divmod(total_seconds, 3600)
    minutes, seconds = divmod(remainder, 60)
    if hours:
        return f"{hours:02d}:{minutes:02d}:{seconds:02d}"
    return f"{minutes:02d}:{seconds:02d}"
