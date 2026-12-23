"""The per-site line for an Unknown result."""


from sherlock_project.notify import QueryNotifyPrint
from sherlock_project.result import QueryResult, QueryStatus


def printed(monkeypatch, capsys, context):
    notify = QueryNotifyPrint(print_all=True)
    notify.update(
        QueryResult(
            "alice", "Example", "https://example.com/alice", QueryStatus.UNKNOWN, context=context
        )
    )
    return capsys.readouterr().out


def test_unknown_without_context_does_not_print_none(capsys):
    output = printed(None, capsys, None)

    assert "Example:" in output
    assert "None" not in output


def test_unknown_with_context_still_prints_it(capsys):
    output = printed(None, capsys, "Timeout Error")

    assert "Timeout Error" in output
