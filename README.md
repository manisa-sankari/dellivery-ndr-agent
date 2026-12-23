# Dellivery NDR Rescue Agent

## Setup (Windows PowerShell)

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r backend\requirements.txt
```

## Run Tests

```powershell
cd backend
pytest -q
cd ..
```

## TMS Sandbox Probe & Pilot Pack Inspection

1. Create a sandbox tenant once (saves response to `.env`, git-ignored):

```powershell
python scripts\probe_tms.py create-tenant <team-name>
```

2. Add your `TMS_API_KEY` to `.env`, load it into your PowerShell session, and run read-only checks:

```powershell
Get-Content .env | ForEach-Object {
    if ($_ -match '^\s*([^#][^=]+)=(.*)$') {
        Set-Item -Path "env:$($matches[1].Trim())" -Value $matches[2].Trim()
    }
}
python scripts\probe_tms.py read
```

3. Inspect a pilot pack ZIP (counts and missingness only, no raw PII):

```powershell
python scripts\inspect_pilot_pack.py data\<pilot-pack>.zip
```

Keep the pilot pack and any local SQLite databases in `data/` or outside the repo (git-ignored).
