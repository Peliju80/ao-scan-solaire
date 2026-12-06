/* Nom du répertoire proposé (fiche AO, 21/09/2026) : copie en un clic du champ #nom-repertoire-valeur dans le presse-papiers,
   retour discret « Copié » (2 s) dans #nom-repertoire-etat. Aucune requête réseau, aucune écriture, aucun formulaire : le nom est
   recalculé côté serveur à chaque affichage de la fiche. navigator.clipboard (contexte sécurisé : https, 127.0.0.1, localhost) en
   priorité, sinon sélection du champ + document.execCommand("copy"). Chargé par ao_fiche.html seulement. */
(function () {
  var bouton = document.getElementById("nom-repertoire-copier"), champ = document.getElementById("nom-repertoire-valeur"), etat = document.getElementById("nom-repertoire-etat");
  if (!bouton || !champ) return;
  var minuteur = null;
  function message(texte, classe) {
    if (!etat) return;
    etat.textContent = texte; etat.className = "petit " + (classe || "discret");
    clearTimeout(minuteur); minuteur = setTimeout(function () { etat.textContent = ""; }, 2000);
  }
  function copieClassique(texte) {
    try {
      champ.focus({ preventScroll: true }); champ.select();
      if (champ.setSelectionRange) champ.setSelectionRange(0, texte.length);
      return !!(document.execCommand && document.execCommand("copy"));
    } catch (e) { return false; }
  }
  function resultat(ok) {
    message(ok ? "Copié" : "Copie impossible : sélectionnez le texte puis Ctrl+C.", ok ? "ok-txt" : "alerte");
  }
  champ.addEventListener("focus", function () { champ.select(); });
  bouton.addEventListener("click", function (ev) {
    ev.preventDefault();
    var texte = champ.value || "";
    if (!texte) { message("Aucun nom à copier.", "alerte"); return; }
    if (navigator.clipboard && navigator.clipboard.writeText) {
      navigator.clipboard.writeText(texte).then(function () { resultat(true); }, function () { resultat(copieClassique(texte)); });
    } else {
      resultat(copieClassique(texte));
    }
  });
})();
