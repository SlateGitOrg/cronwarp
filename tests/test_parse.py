import pytest

from cronwarp.parse import CronParseError, parse_crontab, parse_crontab_strict

USER_TAB = """\
# nightly jobs
MAILTO=ops
SHELL=/bin/bash

30 2 * * * /opt/bin/settle --all
CRON_TZ=Europe/London
@daily /opt/bin/london-close
5-55/10 */6 * * mon-fri /opt/bin/poll
CRON_TZ=
0 0 * * 7 /opt/bin/weekly
@reboot /opt/bin/warmup
"""


def test_user_crontab_entries_env_and_tz_blocks():
    tab = parse_crontab(USER_TAB, file="crontabs/ops")
    assert not tab.errors
    assert [(e.line, e.schedule_text, e.tz) for e in tab.entries] == [
        (5, "30 2 * * *", None),
        (7, "0 0 * * *", "Europe/London"),
        (8, "5-55/10 */6 * * mon-fri", "Europe/London"),
        (10, "0 0 * * 7", None),
        (11, "@reboot", None),
    ]
    assert [(v.name, v.value) for v in tab.env] == [
        ("MAILTO", "ops"),
        ("SHELL", "/bin/bash"),
        ("CRON_TZ", "Europe/London"),
        ("CRON_TZ", ""),
    ]
    assert tab.entries[0].command == "/opt/bin/settle --all"
    assert tab.entries[0].user is None


def test_reboot_is_recorded_but_never_scheduled():
    entry = parse_crontab(USER_TAB).entries[-1]
    assert entry.reboot and entry.expr is None and entry.fields == ()


def test_macros_in_entries_expand_to_fields():
    entry = parse_crontab("@midnight /bin/true").entries[0]
    assert entry.fields == ("0", "0", "*", "*", "*")
    assert entry.macro == "@midnight"


def test_system_crontab_has_a_user_field():
    text = (
        "TZ=America/New_York\n"
        "17 * * * * root cd / && run-parts /etc/cron.hourly\n"
        "@daily www /bin/x\n"
    )
    tab = parse_crontab(text, file="cron.d/web", system=True)
    assert [(e.user, e.command, e.tz) for e in tab.entries] == [
        ("root", "cd / && run-parts /etc/cron.hourly", "America/New_York"),
        ("www", "/bin/x", "America/New_York"),
    ]


def test_tz_alias_variable_and_quotes():
    tab = parse_crontab('TZ="Asia/Kolkata"\n0 9 * * * /bin/x\n')
    assert tab.entries[0].tz == "Asia/Kolkata"


@pytest.mark.parametrize(
    ("line", "number", "field"),
    [
        ("61 * * * * /bin/x", 3, "minute"),
        ("*/0 * * * * /bin/x", 3, "minute"),
        ("0 25 * * * /bin/x", 3, "hour"),
        ("0 0 * * * ", 3, "command"),
        ("0 0 *", 3, "month"),
        ("@sometimes /bin/x", 3, "macro"),
        ("CRON_TZ=Mars/Olympus", 3, "CRON_TZ"),
    ],
)
def test_errors_carry_file_line_and_field(line, number, field):
    tab = parse_crontab(f"# header\n\n{line}\n", file="crontabs/ops")
    assert len(tab.errors) == 1
    error = tab.errors[0]
    assert (error.file, error.line, error.field) == ("crontabs/ops", number, field)
    assert str(error).startswith(f"crontabs/ops:{number}: field '{field}'")


def test_errors_do_not_stop_the_parse():
    tab = parse_crontab("61 * * * * a\n0 0 * * * b\n*/0 * * * * c\n")
    assert [e.line for e in tab.errors] == [1, 3]
    assert [e.line for e in tab.entries] == [2]


def test_strict_raises_the_first_error():
    with pytest.raises(CronParseError) as info:
        parse_crontab_strict("0 0 * * * ok\n61 * * * * bad\n", file="x")
    assert (info.value.line, info.value.field) == (2, "minute")


def test_system_line_without_user_is_an_error():
    tab = parse_crontab("0 0 * * *\n", system=True)
    assert tab.errors[0].field == "user"


def test_seven_equals_zero_in_a_parsed_entry():
    a = parse_crontab("0 0 * * 7 x").entries[0].expr
    b = parse_crontab("0 0 * * 0 x").entries[0].expr
    assert a == b
