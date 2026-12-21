import datetime
import webbrowser
import psutil


def get_pc_stats() -> str:
    """Get the computer's current CPU usage, RAM usage, and battery percentage.

    Returns:
        A short status string with CPU, RAM, and battery info.
    """
    cpu = psutil.cpu_percent(interval=0.5)
    ram = psutil.virtual_memory().percent
    battery = psutil.sensors_battery()
    bat_text = f"{battery.percent}% ({'charging' if battery.power_plugged else 'unplugged'})" if battery else "N/A"
    return f"CPU: {cpu}%, RAM: {ram}%, Battery: {bat_text}"


def get_current_time() -> str:
    """Get the current local date and time.

    Returns:
        Current date and time formatted cleanly.
    """
    now = datetime.datetime.now()
    return now.strftime("%A, %d %B %Y, %I:%M %p")


def open_website(url: str) -> str:
    """Open a website URL in the user's default web browser.

    Args:
        url: The full website URL starting with https:// (for example https://youtube.com)

    Returns:
        Confirmation message showing which URL was opened.
    """
    if not url.startswith(("http://", "https://")):
        url = "https://" + url
    webbrowser.open(url)
    return f"Opened {url} in the browser."