# plex-pomocnik

Webový pomocník pro úklid audioknih v Plexu. Najde rozdělená alba jedné knihy, spojí je a z databazeknih.cz doplní autora, název, popis a obálku.

## Co dělá

- Projde hudební knihovnu Plexu s audioknihami a seskupí soubory do knih.
- Ke každé knize najde shodu v databazeknih.cz.
- Jisté shody zapíše do Plexu, nejisté nechá na ručním potvrzení (použít, přeskočit, hledat jinak, vrátit).
- Audio soubory nikdy nemění ani nemaže. Upravuje jen metadata v Plexu.

## Instalace na Unraid

1. Zkopírujte `unraid-template.xml` do `/boot/config/plugins/dockerMan/templates-user/` na Unraidu.
2. Docker -> Add Container -> v seznamu šablon vyberte `plex-pomocnik`.
3. Zkontrolujte port (8765) a cestu `/config` (výchozí `/mnt/user/appdata/plex-pomocnik`), potvrďte Apply.
4. Webové rozhraní otevřete z Docker menu (WebUI) nebo na `http://<unraid-ip>:8765/`.

Obraz: `ghcr.io/aeloth666/plex-pomocnik:latest`. Pro první nasazení lze obraz sestavit přímo na Unraidu:
`docker build tools/plex-pomocnik -t ghcr.io/aeloth666/plex-pomocnik:latest`.

Proměnné: `TZ` (Europe/Prague), `PUID`/`PGID` (99/100, Unraid nobody:users).

## První spuštění

1. Na přihlašovací stránce klikněte na „Přihlásit se k Plexu“, v nové záložce se přihlaste k účtu Plex a vyberte server.
2. Vyberte knihovnu s audioknihami.
3. První běh je jen průzkum: nic se nezapisuje, výsledky se pouze zobrazí.
4. Ověřte sloučení na jedné rozdělené knize (např. HP7) skriptem `probe.py` (viz níže):
   ```
   docker exec -u 99:100 -it plex-pomocnik python scripts/probe.py --db /config/pomocnik.db --book "Rowlingová/Harry Potter 7" --merge
   ```
   Skript knihu sloučí a porovná stav před a po. Jen když zůstanou všechny ratingKey, všechny pozice (viewOffset)
   a pořadí stop je správné, uloží příznak `merge_verified=1`. Zkontrolujte pozici i v Plexu a v aplikaci Audioknihy.
   Pokud jste sloučení zkontrolovali sami, příznak lze nastavit ručně: `probe.py --db /config/pomocnik.db --verify-ok`.
5. Projděte seznamy a teprve potom klikněte na „Zapsat jisté shody“.

Bez příznaku `merge_verified` pomocník po potvrzení zapisuje jen údaje knih, které leží v jednom albu. Rozdělené knihy
a opravy autora (sloučení autorů) čekají se zprávou „čeká na povolení slučování“ a přehled ukazuje upozornění
„Slučování alb čeká na ověření na jedné knize“.

## Bezpečnost

Aplikace je určena pouze pro domácí síť (LAN) a nemá vlastní přihlášení. Nevystavujte port 8765 do internetu. Přístupový token k serveru Plex se ukládá do /config/pomocnik.db (do logů se nezapisuje ani se nezobrazuje), proto /config chraňte. Token účtu plex.tv zůstává jen v paměti.

## probe.py

Skript `scripts/probe.py` zkusmo zpracuje jednu knihu proti živému Plexu. Standardně jen čte, zápis (`--merge`) vyžaduje potvrzení.

```
cd tools/plex-pomocnik
pip install ".[dev]"
python scripts/probe.py --url http://<plex-ip>:32400 --token <token> --section <id> --book "Autor/Kniha"
```

Parametry: `--db` (místo url/token/section použije `pomocnik.db`), `--merge` (zapíše; s `--db` po čistém výsledku uloží `merge_verified=1`), `--yes` (bez potvrzení), `--verify-ok` (jen s `--db`: nastaví `merge_verified=1` ručně, bez dotazu na Plex).

## Vývoj

```
pip install ".[dev]"
python -m pytest -q
CONFIG_DIR=./cfg python -m pomocnik
```