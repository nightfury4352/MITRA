# Start here (new laptop)

1. Unzip this folder anywhere, e.g. `Documents\MITRA`.
2. Install **Python 3.12+** from https://www.python.org/downloads/ (tick **Add python.exe to PATH**).
3. Open PowerShell in this folder and run:

   ```powershell
   powershell -ExecutionPolicy Bypass -File .\run.ps1
   ```

   Or simply double-click **`Start MITRA.bat`** in this folder (close its window to stop MITRA).

   The first run takes about a minute. MITRA opens at **http://localhost:8001** with all jobs, candidates,
   settings, the Zoho connection and the Claude key, exactly as before. Keep port 8001: Zoho's sign-in redirect uses it.
4. Optional check: `powershell -ExecutionPolicy Bypass -File .\tests\run_tests.ps1` (simulated, nothing billed).
5. To continue with Claude: install the Claude desktop app, sign in, open this folder in the **Code** tab.
   Claude reads `CLAUDE.md` automatically. The build history is in `docs\session-history\`.

| Read this | For |
|---|---|
| `docs\MITRA-Guide-and-Status.docx` | Plain-language guide + what works today |
| `docs\ARCHITECTURE.md` | Technical details and known risks |
| `docs\COPILOT_INTEGRATION.md` | Copilot Studio agent plan |
| `README.md` | Setup guides (Zoho, Claude, email, flows) |

**Private:** this folder contains the Claude API key, the Zoho access token and candidates' personal data.
Don't share it or upload it anywhere public.
