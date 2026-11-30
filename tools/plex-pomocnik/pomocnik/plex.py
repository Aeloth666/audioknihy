"""Plex client: PIN auth, server discovery and library read/edit calls."""
from __future__ import annotations

import re

import httpx

from pomocnik.books import Track

PRODUCT = "Plex Pomocnik"
PLEX_TV = "https://plex.tv"
PAGE = 500
TIMEOUT = httpx.Timeout(30.0, connect=10.0)
PROBE_LOCAL = httpx.Timeout(4.0, connect=3.0)
PROBE_REMOTE = httpx.Timeout(8.0, connect=6.0)


_TOKEN_PARAM = re.compile(r"(X-Plex-Token=)[^&\s]+", re.IGNORECASE)


def redact(text: str, *secrets: str | None) -> str:
    """Nahradí zadaná tajemství a každé X-Plex-Token=... v textu za ***."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return _TOKEN_PARAM.sub(r"\1***", text)


class PlexError(Exception):
    """Any failed Plex call. Messages never contain the token.

    status: HTTP status code, or None for connection errors and unexpected responses.
    """

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def item_level(e: PlexError) -> bool:
    """Chyba jedné položky (4xx kromě 401): položka se označí a běh pokračuje.

    401 (neplatný token) a chyby spojení se týkají celého serveru a běh ukončí.
    """
    s = getattr(e, "status", None)
    return s is not None and 400 <= s < 500 and s != 401


def _first(items: list | None, default=None):
    return items[0] if items else default


class Plex:
    def __init__(self, http: httpx.Client, client_id: str):
        self.http = http
        self.client_id = client_id
        self.base = ""
        self.token = ""

    # -- plumbing ---------------------------------------------------------
    def _headers(self, token: str | None) -> dict[str, str]:
        h = {
            "X-Plex-Client-Identifier": self.client_id,
            "X-Plex-Product": PRODUCT,
            "Accept": "application/json",
        }
        if token:
            h["X-Plex-Token"] = token
        return h

    def _send(self, method: str, url: str, token: str | None, params=None,
              extra_headers: dict | None = None, timeout=TIMEOUT) -> httpx.Response:
        headers = self._headers(token)
        if extra_headers:
            headers.update(extra_headers)
        try:
            r = self.http.request(method, url, params=params, headers=headers, timeout=timeout)
        except httpx.HTTPError as e:
            raise PlexError(f"{method} {httpx.URL(url).path}: {type(e).__name__}") from None
        if r.status_code >= 400:
            raise PlexError(f"{method} {httpx.URL(url).path}: HTTP {r.status_code}", r.status_code)
        return r

    def _call(self, method: str, path: str, params=None, extra_headers: dict | None = None) -> httpx.Response:
        if not self.base:
            raise PlexError("Not connected to a Plex server")
        return self._send(method, self.base + path, self.token, params, extra_headers)

    def _container(self, path: str, params=None, extra_headers: dict | None = None) -> dict:
        r = self._call("GET", path, params, extra_headers)
        try:
            return r.json()["MediaContainer"]
        except (ValueError, KeyError):
            raise PlexError(f"GET {path}: unexpected response") from None

    def _paged(self, path: str, params: dict) -> list[dict]:
        out: list[dict] = []
        start = 0
        while True:
            c = self._container(path, params, {
                "X-Plex-Container-Start": str(start),
                "X-Plex-Container-Size": str(PAGE),
            })
            items = c.get("Metadata") or []
            out.extend(items)
            start += PAGE
            total = c.get("totalSize")
            if not items:
                break
            if total is not None:
                if start >= int(total):
                    break
            elif len(items) < PAGE:  # bez totalSize: konec až na kratší (nebo prázdné) stránce
                break
        return out

    # -- auth / discovery -------------------------------------------------
    def start_pin(self) -> tuple[int, str]:
        r = self._send("POST", f"{PLEX_TV}/api/v2/pins", None, {"strong": "true"})
        j = r.json()
        return int(j["id"]), j["code"]

    def check_pin(self, pin_id: int) -> str | None:
        r = self._send("GET", f"{PLEX_TV}/api/v2/pins/{pin_id}", None)
        return r.json().get("authToken") or None

    def servers(self, token: str) -> list[tuple[str, str, str]]:
        """Servers owned by the account as (name, url, access_token); shared servers are skipped.

        url is the first connection that answered /identity (local, remote, relay) and
        access_token is the token that succeeded in that probe (the server's own token,
        which differs from the user token on shared servers). Returns [] only when the
        account has no servers; raises PlexError when servers exist but none responded.
        """
        r = self._send("GET", f"{PLEX_TV}/api/v2/resources", token,
                       {"includeHttps": "1", "includeRelay": "1"})
        out: list[tuple[str, str, str]] = []
        unreachable: list[str] = []
        for res in r.json():
            if "server" not in (res.get("provides") or "").split(","):
                continue
            # Jen vlastní servery: do sdílených knihoven cizích serverů se nesmí zapisovat.
            if not res.get("owned"):
                continue
            srv_token = res.get("accessToken") or token
            conns = sorted(res.get("connections") or [],
                           key=lambda c: 2 if c.get("relay") else (0 if c.get("local") else 1))
            for c in conns:
                uri = c["uri"].rstrip("/")
                timeout = PROBE_LOCAL if c.get("local") else PROBE_REMOTE
                try:
                    self._send("GET", f"{uri}/identity", srv_token, timeout=timeout)
                except PlexError:
                    continue
                out.append((res["name"], uri, srv_token))
                break
            else:
                unreachable.append(res["name"])
        if unreachable and not out:
            raise PlexError("No Plex server responded: " + ", ".join(unreachable))
        return out

    def connect(self, url: str, token: str) -> None:
        self.base = url.rstrip("/")
        self.token = token

    # -- library ----------------------------------------------------------
    def music_sections(self) -> list[tuple[str, str, list[str]]]:
        c = self._container("/library/sections")
        return [
            (d["key"], d["title"], [loc["path"] for loc in d.get("Location") or []])
            for d in c.get("Directory") or [] if d.get("type") == "artist"
        ]

    @staticmethod
    def _track(m: dict) -> Track | None:
        part = _first(_first(m.get("Media"), {}).get("Part"), {})
        if not part.get("file"):
            return None
        return Track(
            rating_key=str(m["ratingKey"]),
            file=part["file"],
            album_key=str(m.get("parentRatingKey", "")),
            artist_key=str(m.get("grandparentRatingKey", "")),
            index=int(m.get("index") or 0),
            view_offset=int(m.get("viewOffset") or 0),
            added_at=int(m.get("addedAt") or 0),
        )

    def tracks(self, section: str) -> list[Track]:
        out = (self._track(m) for m in self._paged(f"/library/sections/{section}/all", {"type": "10"}))
        return [t for t in out if t is not None]

    def recently_added(self, section: str, since_epoch: int) -> list[Track]:
        """Tracks with addedAt > since_epoch, newest first; stops paging at the first older one."""
        out: list[Track] = []
        start = 0
        while True:
            c = self._container(f"/library/sections/{section}/all",
                                {"type": "10", "sort": "addedAt:desc"}, {
                                    "X-Plex-Container-Start": str(start),
                                    "X-Plex-Container-Size": str(PAGE),
                                })
            items = c.get("Metadata") or []
            for m in items:
                if int(m.get("addedAt") or 0) <= since_epoch:
                    return out
                t = self._track(m)
                if t is not None:
                    out.append(t)
            start += PAGE
            total = c.get("totalSize")
            if not items or (start >= int(total) if total is not None else len(items) < PAGE):
                return out

    def albums(self, section: str) -> dict[str, dict]:
        return {
            str(m["ratingKey"]): {"title": m.get("title", ""), "artist_key": str(m.get("parentRatingKey", "")),
                                  "thumb": m.get("thumb")}
            for m in self._paged(f"/library/sections/{section}/all", {"type": "9"})
        }

    def artists(self, section: str) -> dict[str, str]:
        return {
            str(m["ratingKey"]): m.get("title", "")
            for m in self._paged(f"/library/sections/{section}/all", {"type": "8"})
        }

    def metadata(self, key: str) -> dict:
        c = self._container(f"/library/metadata/{key}")
        return _first(c.get("Metadata"), {})

    def children(self, key: str) -> list[dict]:
        return self._paged(f"/library/metadata/{key}/children", {})

    # -- edits ------------------------------------------------------------
    def merge(self, target_key: str, other_keys: list[str]) -> None:
        self._call("PUT", f"/library/metadata/{target_key}/merge", {"ids": ",".join(other_keys)})

    def edit(self, section: str, key: str, type_: int,
             fields: dict[str, str | int | list[str]], lock: bool = True,
             remove_genres: list[str] | None = None) -> None:
        """remove_genres: tags removed via `genre[].tag.tag-=a,b` (genre[i].tag.tag only adds).

        lock=True locks every written field (`<field>.locked=1`); lock=False unlocks them
        (`<field>.locked=0`), which revert uses so Plex may refresh them again.
        """
        flag = "1" if lock else "0"
        params: list[tuple[str, str]] = [("type", str(type_)), ("id", str(key))]
        if remove_genres:
            params.append(("genre[].tag.tag-", ",".join(remove_genres)))
            if "genre" not in fields:
                params.append(("genre.locked", flag))
        for name, value in fields.items():
            if isinstance(value, list):
                params += [(f"{name}[{i}].tag.tag", str(v)) for i, v in enumerate(value)]
            else:
                params.append((f"{name}.value", str(value)))
            params.append((f"{name}.locked", flag))
        self._call("PUT", f"/library/sections/{section}/all", params)

    def set_poster(self, key: str, url: str) -> None:
        self._call("POST", f"/library/metadata/{key}/posters", {"url": url})
        self._call("PUT", f"/library/metadata/{key}", {"thumb.locked": "1"})

    def set_position(self, track_key: str, offset_ms: int) -> None:
        duration = int(self.metadata(track_key).get("duration") or 0)
        self._call("GET", "/:/timeline", {
            "ratingKey": track_key,
            "key": f"/library/metadata/{track_key}",
            "state": "stopped",
            "time": str(offset_ms),
            "duration": str(duration),
        })
