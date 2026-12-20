# The Knight — Autonomous Virtual Paper-Trading Bot (Cloud Ready)

> **100 % Simulation Virtuelle (`10 000 €` fictifs, zéro argent réel, zéro API courtier)**

### 👉 [Ouvrir le Dashboard Live (GitHub Pages)](https://vnasp03.github.io/the-knight-paper-trader/)

- **Univers :** **160 actifs réels** (`50` FR/EU, `50` US, `50` Asie, `10` ETF/Macro) + **9 devises** + **`^VIX`**.
- **Règles déterministes `10/10` (« Let Winners Run ») :**
  - Stop-loss **`-10 %`** (prioritaire), cap **`15 %`/action**, plafond sectoriel **`30 %`**, sortie **`Weak`**, réduction **`High Vol`** (`> 60 %`).
  - Filtre de régime **`^VIX`** (plancher cash dynamique **`5 %` / `10 %` / `20 %`**) + **`Prix > SMA 200`**.
  - **Volatility Sizing (`1 / Vol`)** borné `[3 %, 8 %]`, max **`5` trades/jour**, frais **`5 bps`**.
  - Prise de profit `RSI > 72` **désactivée** après le backtest 2022–2026 (`+143,5 %` vs `+91,9 %`, Sharpe `1,12` vs `0,92`).

## Dernier rapport visuel
![The Knight — Dernier Rapport](outputs/knight_daily_report.png)

*(Voir [outputs/knight_report_latest.md](outputs/knight_report_latest.md) et [data/audit_log.csv](data/audit_log.csv).)*

## Mise en ligne en 2 minutes (pour tourner même Mac éteint !)
1. Crée un dépôt GitHub **privé ou public** nommé **`the-knight-paper-trader`**.
2. Glisse-dépose tout le contenu de ce dossier dans le dépôt (**y compris le dossier caché `.github/workflows/the_knight.yml`** — sur macOS, appuie sur **`Cmd + Shift + .`** dans le Finder pour voir `.github`).
3. Dans GitHub → **Settings → Actions → General → Workflow permissions**, vérifie que **« Read and write permissions »** est coché.
4. Va dans **Actions → `The Knight — Cloud Auto Paper Trading` → `Run workflow`** pour tester une 1ʳᵉ fois !

Ensuite, **GitHub exécute `auto_trader.py` + `generate_report.py` automatiquement du lundi au vendredi (`09h30 · 16h30 · 22h30` heure de Paris en hiver)**, même si ton Mac est complètement éteint !
