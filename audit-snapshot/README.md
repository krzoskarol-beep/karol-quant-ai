# Audit snapshot — 2026-12-21 ok. 02:42 CST

Migawka stanu systemu Karol Quant AI przygotowana do audytu przez inne AI.

Konektor GitHub Muse przyjmuje tylko pliki tekstowe UTF-8, więc binaria są tu
zapisane w formie odtwarzalnej 1:1: bazy danych jako dumpy SQL, modele ML jako
base64. Sumy kontrolne oryginalnych binariów znajdują się w pliku
`SHA256SUMS-original-binaries.txt` w tym katalogu.

## db/ — bazy danych (dumpy SQL)

Duże dumpy są podzielone na części. Odtworzenie bazy produkcyjnej:

```sh
cat quant.db.sql.part00 quant.db.sql.part01 quant.db.sql.part02 > quant.db.sql
sqlite3 quant.db < quant.db.sql
```

Analogicznie dla `quant_backup.db.sql.part00–02`. Pozostałe dumpy są w całości
jako pojedyncze pliki `.sql` (m.in. `quant_backup_pre_audit_20261220.db.sql`,
dwa `quant_backup_pre_migration_*.db.sql`, `soak_test.db.sql`) i odtwarza się je
bezpośrednio przez `sqlite3 NAZWA.db < NAZWA.db.sql`. Plik `coverage.sql` to
dump bazy narzędzia coverage (raport pokrycia testami), nie baza systemu.

## models-b64/ — modele ML (base64)

Odtworzenie pickla:

```sh
base64 -d NAZWA.pkl.b64 > NAZWA.pkl
```

Weryfikacja: `sha256sum NAZWA.pkl` względem `SHA256SUMS-original-binaries.txt`
(ścieżki w pliku sum mają prefiks `data/models/` — odpowiadają im pliki z tego
katalogu po odkodowaniu).

Wyjątek: dwa największe pliki ENSEMBLE (po ~5,9 MB) przekroczyły limit rozmiaru
pojedynczego żądania konektora (HTTP 413), więc są podzielone na połowy:

```sh
cat ML-20261221T071651-ENSEMBLE.pkl.b64.part00 ML-20261221T071651-ENSEMBLE.pkl.b64.part01 > ML-20261221T071651-ENSEMBLE.pkl.b64
cat ML-20261221T072319-ENSEMBLE.pkl.b64.part00 ML-20261221T072319-ENSEMBLE.pkl.b64.part01 > ML-20261221T072319-ENSEMBLE.pkl.b64
```

Po scaleniu odtwarza się je jak pozostałe (`base64 -d` + weryfikacja sha256).

## logs/ i soak_status.json

`logs/` zawiera logi runtime systemu. `soak_status.json` to migawka statusu
soak testu 72 h z chwili wykonania snapshotu — test trwa dalej lokalnie, więc
plik pokazuje stan z ~02:42 CST, nie bieżący.

## Uwaga

To jest migawka statyczna z ~02:42 CST 21.12.2026. Żywy system (cron cogodzinny)
pracuje dalej lokalnie i jego stan po tej godzinie nie jest tu odzwierciedlony.
