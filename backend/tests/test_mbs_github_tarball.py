"""MBS (Merkle Build Service): the T2 source tarball follows GitHub's 302 to codeload without leaking credentials."""

import httpx
import pytest

from app.mbs.github import GitHubError, MbsGitHub


def _client(handler):
    return MbsGitHub(http=httpx.Client(transport=httpx.MockTransport(handler), follow_redirects=False))


def test_tarball_follows_codeload_redirect_without_auth():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append((req.url.host, req.headers.get("authorization")))
        if req.url.host == "api.github.com":
            return httpx.Response(
                302, headers={"location": "https://codeload.github.com/o/r/legacy.tar.gz/abc?token=t"}
            )
        return httpx.Response(200, content=b"TARBALL")

    gh = _client(handler)
    assert gh.tarball("o/r", "a" * 40, user_token="ghp_user") == b"TARBALL"
    assert seen == [("api.github.com", "Bearer ghp_user"), ("codeload.github.com", None)]


def test_tarball_error_status_raises():
    gh = _client(lambda req: httpx.Response(404))
    with pytest.raises(GitHubError, match="HTTP 404"):
        gh.tarball("o/r", "b" * 40)


def test_tarball_redirect_loop_is_bounded():
    gh = _client(lambda req: httpx.Response(302, headers={"location": "https://codeload.github.com/loop"}))
    with pytest.raises(GitHubError, match="HTTP 302"):
        gh.tarball("o/r", "c" * 40)


def test_login_for_email_takes_the_most_frequent_author_login():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.params["q"])
        items = [{"author": {"login": "astherath"}}, {"author": None}, {"author": {"login": "astherath"}}]
        items.append({"author": {"login": "someone-else"}})
        return httpx.Response(200, json={"total_count": 4, "items": items})

    assert _client(handler).login_for_email("farce@exowatt.com", None) == "astherath"
    assert seen == ["author-email:farce@exowatt.com"]
    assert _client(lambda r: httpx.Response(200, json={"items": []})).login_for_email("x@exowatt.com", None) is None


def test_a_read_the_app_may_not_make_falls_back_to_the_submitters_token():
    seen = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.headers.get("authorization"))
        if req.headers.get("authorization") == "Bearer app":
            return httpx.Response(403, json={"message": "Resource not accessible by integration"})
        return httpx.Response(200, json={"number": 61, "head": {"sha": "d" * 40}})

    gh = MbsGitHub(
        app_auth=lambda repo: {"Authorization": "Bearer app"}, http=httpx.Client(transport=httpx.MockTransport(handler))
    )
    assert gh.pull("o/r", 61, user_token="ghp_user")["number"] == 61
    assert seen == ["Bearer app", "Bearer ghp_user"]
    seen.clear()
    with pytest.raises(GitHubError, match="HTTP 403"):  # no submitter token: the App's answer stands
        gh.pull("o/r", 61)
    assert seen == ["Bearer app"]
    seen.clear()
    with pytest.raises(GitHubError, match="HTTP 403"):  # writes never borrow the submitter's token
        gh._req("POST", "/repos/o/r/statuses/x", repo="o/r", user_token="ghp_user")
    assert seen == ["Bearer app"]
