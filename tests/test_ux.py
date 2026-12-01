import pytest
from sherlock_project import sherlock
from sherlock_interactives import Interactives
from sherlock_interactives import InteractivesSubprocessError

def test_remove_nsfw(sites_obj):
    nsfw_target: str = 'Xvideos'
    assert nsfw_target in {site.name: site.information for site in sites_obj}
    sites_obj.remove_nsfw_sites()
    assert nsfw_target not in {site.name: site.information for site in sites_obj}


# Parametrized sites should *not* include Motherless, which is acting as the control
@pytest.mark.parametrize('nsfwsites', [
    ['Xvideos'],
    ['Xvideos', 'Erome'],
])
def test_nsfw_explicit_selection(sites_obj, nsfwsites):
    for site in nsfwsites:
        assert site in {site.name: site.information for site in sites_obj}
    sites_obj.remove_nsfw_sites(do_not_remove=nsfwsites)
    for site in nsfwsites:
        assert site in {site.name: site.information for site in sites_obj}
        assert 'Motherless' not in {site.name: site.information for site in sites_obj}

def test_wildcard_username_expansion():
    assert sherlock.check_for_parameter('test{?}test') is True
    assert sherlock.check_for_parameter('test{.}test') is False
    assert sherlock.check_for_parameter('test{}test') is False
    assert sherlock.check_for_parameter('testtest') is False
    assert sherlock.check_for_parameter('test{?test') is False
    assert sherlock.check_for_parameter('test?}test') is False
    assert sherlock.multiple_usernames('test{?}test') == ["test_test" , "test-test" , "test.test"]


@pytest.mark.parametrize('cliargs', [
    '',
    '--site urghrtuight --egiotr',
    '--',
])
def test_no_usernames_provided(cliargs):
    with pytest.raises(InteractivesSubprocessError, match=r"error: the following arguments are required: USERNAMES"):
        Interactives.run_cli(cliargs)


def test_read_input_file_skips_blank_and_comment_lines(tmp_path):
    names = tmp_path / "names.txt"
    names.write_text("\ufeffalice\n\n# a comment\n  bob  \n", encoding="utf-8")
    assert sherlock.read_input_file(str(names)) == ["alice", "bob"]


def test_merge_usernames_keeps_order_and_drops_repeats():
    assert sherlock.merge_usernames(["b", "a"], ["a", "c", "b"]) == ["b", "a", "c"]


def test_input_file_with_no_usernames_is_an_error(tmp_path):
    names = tmp_path / "names.txt"
    names.write_text("# only a comment\n", encoding="utf-8")
    with pytest.raises(InteractivesSubprocessError, match=r"error: the following arguments are required: USERNAMES"):
        Interactives.run_cli(f"--input-file {names}")


def test_missing_input_file_is_reported():
    with pytest.raises(InteractivesSubprocessError, match=r"error: could not read"):
        Interactives.run_cli("--input-file /nonexistent/names.txt")


def test_unrecognized_arguments_are_still_rejected():
    with pytest.raises(InteractivesSubprocessError, match=r"error: unrecognized arguments: --bogus"):
        Interactives.run_cli("someuser --bogus")
