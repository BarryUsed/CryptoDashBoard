# CryptoDashBoard — Portfolio DeFi Monitor

Monitor de posiciones en Kamino, Jupiter Lend y AAVE v3 (Arbitrum y Base).
Se ejecuta cada hora en GitHub Actions (`.github/workflows/monitor.yml`):

- Alertas por Telegram (Health Factor crítico, liquidaciones) y resumen diario
  con el dashboard adjunto.
- `portfolio_state.json` guarda historial, capital invertido y precios de
  entrada; cada ejecución lo actualiza y lo sube al repositorio.
- El dashboard de cada ejecución se puede descargar en Actions → ejecución →
  Artifacts → `dashboard` (7 días).

## Claves (Settings → Secrets and variables → Actions)
`TELEGRAM_TOKEN`, `TELEGRAM_CHAT_ID`, `HELIUS_API_KEY`. Nunca en el código.

## Ejecución local
`run_dashboard.bat` (Windows), con las claves en un archivo `.env` (no versionado).
