# Pomocník metadat pro audioknihy v Plexu – návrh

Datum: 2026-11-24
Stav: návrh ke schválení

## Proč

Knihovna audioknih na Plexu (hudební typ knihovny, Unraid, `/mnt/user/AudioKnihy/AudioKnihy/`, struktura `Autor/Kniha/(CD1…)/soubory`) má v Plexu nepořádek:

- autoři ani knihy nejsou spárované, chybí fotky autorů a obaly,
- knihy rozdělené na CD (`CD1`, `CD2`…) jsou v Plexu **víc alb**,
- Audnexus nic nenajde (jen Audible), Last.fm jen občas a někdy cizího hudebníka,
- ruční oprava v Plexu je pracná.

Uživatel chce, aby Plex autory a knihy správně poznal a měl k nim fotky, obaly a popisy. Opravy se pak propíšou i do aplikace Audioknihy, která bere obrázky z Plexu.

## Zjištění, která určují řešení

- Klasické doplňky Plexu (`.bundle`, např. Audnexus) novější Plex Media Server od 04/2025 nenačítá a v roce 2026 je Plex ruší úplně.
- Nové „Custom Metadata Providers“ zatím podporují jen filmy a seriály; hudba má přijít bez termínu.
- Proto nevzniká doplněk Plexu, ale **samostatný pomocník**, který zapisuje do Plexu přes jeho HTTP API.
- Česká data dobře pokrývá Databáze knih (databazeknih.cz): obaly, popisy, autoři s fotkou a životopisem. Aplikace z ní už bere obaly (`CoverSearch.parseDatabazeKnih`), takže formát výsledků hledání je ověřený.

## Cíle

1. Každá kniha (složka) je v Plexu **jedno album** pod správným autorem; knihy rozdělené na CD se sloučí. Pořadí stop zůstane CD1 → CD2 → … a v rámci CD podle názvu souboru.
2. Albu se doplní název knihy, obal, popis, rok, žánry a série s pořadím (pokud jsou).
3. Autorovi se doplní fotka a životopis.
4. Zapsaná pole se v Plexu **zamknou**, aby je další skenování nebo agent nepřepsal.
5. Webová stránka (česky) ukáže, co je hotové, co je nejisté a co se nenašlo. Správnou knihu nebo autora jde vybrat jedním klikem, případně vlastním hledáním.
6. Běží samo: po přidání nových knih a jednou denně.

## Mimo rozsah

- Úpravy audio souborů (tagy, přejmenování) ani zápis jakýchkoli souborů do složek knihovny. Obrázky jako soubory `artist.jpg` a `cover.jpg` jsou jako záloha odložené na později.
- Doplněk Plexu (`.bundle` ani Custom Metadata Provider).
- Interpreti a čtenáři jako samostatná metadata.
- Jiné zdroje než Databáze knih. Rozhraní zdroje ale má umožnit přidat další zdroj později.

## Čeho se vyvarovat (selhání, i kdyby to „fungovalo“)

- **Tiché zapsání špatných údajů.** Nejistá shoda se nezapíše automaticky, jde do seznamu ke kontrole.
- **Rozbití aplikace Audioknihy nebo rozposlechu.** Aplikace identifikuje knihu podle cesty ke složce a přehrává stopy podle jejich ratingKey. Sloučení alb nesmí změnit cesty k souborům. Uložené pozice v aplikaci i na serveru musí přežít. Pokud sloučení mění ratingKey stop, musí to builder zjistit dřív, než se sloučí cokoli na ostrých datech.
- **Nevratné změny bez možnosti návratu.** Před každým zápisem se uloží původní hodnoty, aby šlo položku vrátit.
- **Přetěžování Databáze knih.** Nejvýš zhruba 1 požadavek za sekundu, výsledky v mezipaměti.

## Postupy, které jsme zvažovali

| Postup | Co dává | Proč ano / ne |
|---|---|---|
| **A) Pomocník zapisující přes Plex API** | Slučování alb, správné autory, obaly, fotky, popisy, zámky, webová stránka na ruční opravy | **Zvoleno uživatelem.** Funguje se současným Plexem a řeší vše. Je to největší kus práce. |
| B) Jen obrázky do složek + knihovna na „Personal Media“ | Obaly a fotky | Bez popisů, bez slučování a se slabými ručními opravami. Případná budoucí záloha. |
| C) Počkat na Custom Metadata Providers pro hudbu | – | Termín neexistuje. |

## Návrh

### Nasazení
- Docker kontejner na Unraidu se svazkem `/config` (nastavení, token, databáze, mezipaměť) a jedním portem pro webovou stránku.
- Kód leží v repozitáři Audioknihy ve složce `tools/plex-pomocnik/`, s README v češtině a angličtině a šablonou pro Unraid.
- Do složek knihovny nepotřebuje přístup. Cesty k souborům čte z Plex API (`Media.Part.file`).

### Přihlášení a výběr knihovny
- Přihlášení k Plexu PIN kódem přes plex.tv, stejně jako v aplikaci. Token se uloží do `/config`.
- Výběr serveru a hudební knihovny s audioknihami.

### Průzkum (bez zápisu)
- Načte všechny stopy knihovny s cestami a sestaví knihy stejnými pravidly jako aplikace (`BookGrouper`):
  - kniha = složka,
  - podsložky `CD/Disk/Disc + číslo` patří k nadřazené knize,
  - autor = složka nad knihou.
- U každé knihy zjistí, ve kolika albech a pod kolika autory v Plexu leží.
- Výsledek ukáže na stránce: počet knih, kolik je rozdělených, kolik nemá autora, kolik nemá obal.

### Párování s Databází knih
- **Kniha:** hledání podle vyčištěného názvu, bez čísel dílů a „(čte …)“, stejně jako `CoverSearch.cleanTitle`/`searchVariants`. Výsledky se filtrují podle autora a vyhodnotí se jistota shody (název a autor).
  - Jistá shoda: zapíše se sama.
  - Nejistá: jde do seznamu ke kontrole s několika kandidáty.
  - Žádná: seznam „nenalezeno“ s možností vlastního hledání.
- Ze stránky knihy se bere: obal (větší varianta `bmid_`, pokud existuje), popis, rok vydání, žánry, série a pořadí.
- **Autor:** vyhledání autora a ze stránky autora fotka a životopis, stejně s jistotou shody.

### Zápis do Plexu
1. **Sloučení alb jedné knihy** do jednoho (Plex API merge), pokud kniha leží ve víc albech. Pořadí stop CD1 → CD2 … se zachová. Jak (číslo disku nebo přečíslování stop), rozhodne builder podle toho, co Plex po sloučení skutečně dělá.
2. **Správný autor:** album musí být pod autorem podle složky. Pokud je pod cizím nebo prázdným autorem, opraví se. Mechanismus (sloučení autorů, úprava alba) ověří builder v Plex API.
3. **Album:** název, řadicí název (u série tak, aby díly šly po sobě), popis (u série s řádkem „Série: X, díl N“), rok, žánry, obal. Pole se zamknou.
4. **Autor:** fotka a životopis, pole se zamknou.
5. Před zápisem se uloží původní hodnoty a ID sloučených alb, aby šlo položku vrátit.

### Webová stránka (česky)
- **Přehled:** stav posledního běhu, počty (hotovo / ke kontrole / nenalezeno / rozdělené knihy) a tlačítko „Spustit teď“.
- **Ke kontrole / Nenalezeno:** kniha (složka, autor, současný stav v Plexu) a kandidáti s obalem, názvem, autorem a rokem. Tlačítka „Použít“, „Přeskočit“ a pole pro vlastní hledání.
- Stejný seznam pro autory s fotkami kandidátů.
- U hotové položky „Vrátit“ (obnoví původní hodnoty; sloučení alb se nevrací).
- **První spuštění** je jen průzkum: nic se nezapíše, dokud uživatel na stránce nepotvrdí „Zapsat jisté shody“. Další běhy už zapisují jisté shody samy.

### Spouštění
- Jednou denně a při změně knihovny: kontrola nově přidaného zhruba každých 15 minut. Zpracovávají se jen nové nebo změněné knihy; ručně potvrzené volby se nepřepisují.
- **Rozhodnutí uživatele:** po prvním potvrzeném běhu se nově přidané knihy na CD slučují **samy**, bez kliknutí. Platí jen pro CD jedné složky knihy.

### Přístup
- **Rozhodnutí uživatele:** stránka je dostupná jen v domácí síti, bez přihlášení. Kontejner se nevystavuje přes reverzní proxy.

### Zvláštní případy (rozhodnutí autora návrhu)
- **Jedno album s více knihami** (Plex spojí různé složky kvůli shodným tagům): Plex API alba rozdělit neumí. Takové album se na stránce ukáže jako „nejde opravit automaticky“ s výpisem složek a nic se do něj nezapíše.
- **Struktura složek:**
  - Autor = složka přímo pod kořenem knihovny.
  - Kniha = složka se zvukovými soubory, včetně slučování CD.
  - Mezilehlé složky (`Autor/Série/Kniha`) slouží jen jako nápověda k sérii.
  - Složky autora typu „Různí autoři“, „A a B“, „A, B“ nebo soubory přímo v kořeni dostanou změnu autora jen ručně, ze seznamu ke kontrole.
- **Pokud sloučení změní ratingKey stop:** pomocník převede pozice poslechu na serveru (viewOffset / stav přehrání) na nové klíče. Aplikace Audioknihy se smí upravit tak, aby lokální pozice přežily, protože pozici páruje podle cesty ke složce a indexu souboru, ne jen podle ratingKey. Bez ověřeného zachování pozic se slučování nespustí hromadně.
- **Úprava aplikace Audioknihy (v rozsahu):** `BookGrouper` použije název alba z Plexu i u knih na CD, pokud všechny stopy knihy leží v jednom albu. Díky tomu se po sloučení ukáže název z Databáze knih.

### Ověření
- Automatické testy na seskupení knih, čištění názvů, parsování stránek Databáze knih (uložené ukázky HTML) a vyhodnocení jistoty shody.
- Na ostrém serveru nejdřív průzkum. Pak sloučení na jedné rozdělené knize (např. Harry Potter 7, CD1–CD3) s kontrolou, že:
  - je to jedno album se správným pořadím stop,
  - aplikace Audioknihy knihu dál přehrává a pamatuje si pozici.
- Teprve potom zbytek.

## Co je na builderovi

- Jazyk a knihovny. Návrh: Python s malým webovým serverem a SQLite; volba je otevřená.
- Konkrétní volání Plex API pro sloučení, změnu autora alba, pořadí stop a zámky polí. Každé ověřit na kopii nebo jedné knize, než se použije hromadně.
- Práh jistoty shody a formát stránek Databáze knih (vyhledání autorů, stránka knihy a autora).
- Jak se obraz kontejneru dostane na Unraid (sestavení na GitHubu, nebo lokálně).
- Vzhled webové stránky v duchu aplikace Audioknihy (tmavý, velká tlačítka, nic oslnivě světlého).
