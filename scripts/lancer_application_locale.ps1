# Lance l'application LOCALE (Windows) et ouvre le navigateur — cible du raccourci Bureau « Appels d'offres ».
# Usage : powershell -NoProfile -ExecutionPolicy Bypass -File scripts\lancer_application_locale.ps1
# - se place dans le dossier du projet ;
# - utilise le Python du projet (.venv\Scripts\python.exe s'il existe, sinon le `python` du PATH — celui qui a installé les dépendances) ;
# - si http://127.0.0.1:8000/ répond déjà : ouvre simplement le navigateur (jamais de second serveur) ;
# - sinon démarre `python scripts\appli.py serveur` dans une fenêtre de console dédiée (la fermer ou Ctrl+C = arrêt du serveur),
#   attend jusqu'à 30 s que /sante réponde, puis ouvre le navigateur ; en cas d'échec, affiche l'erreur et attend une touche.
# - le serveur local surveille le code Python de src\ et redémarre seul à chaque modification (rechargement automatique, 21/09/2026) :
#   un seul lancement par phase de développement, puis un simple rafraîchissement de la page dans le navigateur. La console dédiée est
#   nécessaire à ce redémarrage sous Windows (uvicorn envoie un Ctrl+C de console au processus serveur).
# Local uniquement : sans effet sur o2switch (mode thread, base donnees\ao.sqlite du poste ; Passenger n'utilise pas cette commande).
$ErrorActionPreference = "Stop"
$Racine = Split-Path -Parent (Split-Path -Parent $MyInvocation.MyCommand.Path)
Set-Location $Racine
$Url = "http://127.0.0.1:8000/"
$Sante = "http://127.0.0.1:8000/sante"

function Serveur-Repond {
    try { $r = Invoke-WebRequest -Uri $Sante -UseBasicParsing -TimeoutSec 2; return ($r.StatusCode -eq 200) } catch { return $false }
}

if (Serveur-Repond) {
    Write-Host "Application déjà en cours : ouverture de $Url"
    Start-Process $Url
    exit 0
}

$Python = Join-Path $Racine ".venv\Scripts\python.exe"
if (-not (Test-Path $Python)) {
    $cmd = Get-Command python -ErrorAction SilentlyContinue
    if ($null -eq $cmd) {
        Write-Host "ERREUR : Python introuvable (ni .venv\Scripts\python.exe, ni `python` dans le PATH)." -ForegroundColor Red
        Read-Host "Appuyez sur Entrée pour fermer" | Out-Null
        exit 1
    }
    $Python = $cmd.Source
}
Write-Host "Démarrage du serveur local avec $Python ..."
$env:PYTHONPATH = Join-Path $Racine "src"
$proc = Start-Process -FilePath $Python -ArgumentList "scripts\appli.py", "serveur" -WorkingDirectory $Racine -PassThru

$pret = $false
for ($i = 0; $i -lt 30; $i++) {
    Start-Sleep -Seconds 1
    if ($proc.HasExited) { break }
    if (Serveur-Repond) { $pret = $true; break }
}
if ($pret) {
    Write-Host "Serveur prêt : ouverture de $Url (fermez la fenêtre du serveur ou Ctrl+C pour l'arrêter)."
    Start-Process $Url
    exit 0
}
if ($proc.HasExited) {
    Write-Host "ERREUR : le serveur s'est arrêté immédiatement (code $($proc.ExitCode)). Vérifiez la fenêtre du serveur : dépendances (pip install -r requirements.txt -r requirements-web.txt), fichier .env, base donnees\ao.sqlite." -ForegroundColor Red
} else {
    Write-Host "ERREUR : le serveur ne répond pas sur $Sante après 30 s. Le port 8000 est peut-être occupé par un autre programme." -ForegroundColor Red
}
Read-Host "Appuyez sur Entrée pour fermer" | Out-Null
exit 1
