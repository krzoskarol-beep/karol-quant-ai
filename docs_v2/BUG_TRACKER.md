# BUG TRACKER — program naprawczy v2 (audyt niezależny, start 2026-12-21)

Punkt odniesienia: audit-fixes @ 487dc6b. Baza wyjściowa: 252 testy zielone.
Metoda: reprodukcja -> test padający -> poprawka -> test zielony -> regresja -> commit.

| ID | Priorytet | Problem | Status |
|----|-----------|---------|--------|
| DOC-1 | INFO | FINAL_VERIFICATION.md/STATUS.md twierdzą, że zdalny HEAD = f1cfcea2 i etapy 10–13 nieopublikowane; faktycznie HEAD = 487dc6b zawiera etapy 1–13 (commit 8c38b56) + snapshoty audytu; dokumenty nieaktualne | POTWIERDZONY (do korekty w AUDIT_V2/FINAL_VERIFICATION_V2) |
| P0-1 | P0 | OVERSELL przez order book: broker.execute() nie przycina planu SELL do posiadanej ilości (legacy przycina, book nie); _apply_sell przy qty>pozycji kasuje pozycję i księguje pełną gotówkę = fikcyjna gotówka. Sprzedaż bez pozycji przez book = TypeError w _apply_sell (broker.py:345) zamiast kontrolowanego REJECTED | POTWIERDZONY testami padającymi |
| P0-4 | P0 | Emergency stop: flaga global_stop w risk_state NIE jest sprawdzana w broker.execute() (tylko API ją ustawia/czyta; żaden wywołujący jej nie egzekwuje) — transakcje przechodzą przy aktywnym STOP | POTWIERDZONY |
| P0-5 | P0 | Cooldown: protection.in_cooldown() sprawdzany tylko w portfolios.run_portfolio_decisions dla BUY ze strategii; broker.execute() go nie zna — copy trading/stream/inne ścieżki odkupują natychmiast po flash crash | POTWIERDZONY |
| P0-3 | P0 | run_cycle.py: Capital Protection wywoływane na broker.equity(...)["equity"] BEZ sprawdzenia complete — częściowa wycena (brak ceny pozycji) zasila protection.update i decyzje o zamknięciu; snapshot_equity zapisuje niekompletną wycenę do equity_snapshots ze świeżym ts (udaje świeżą) | POTWIERDZONY (run_cycle + snapshot) |
| PUSH-1 | INFO | git push HTTPS bez poświadczeń w VM; push realizowany przez GitHub MCP push_files (zatwierdzony). Zdalny HEAD po pushu batcha 1: e26b05a2 (odpowiednik lokalnych commitów c1e7673+poprawka heartbeat) | ROZWIĄZANY (kanał działa) |
