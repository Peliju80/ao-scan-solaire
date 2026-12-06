/* Barre de défilement horizontale COLLANTE du tableau des AO (21/09/2026) : quand le tableau est plus large que son conteneur, sa barre
   native se trouve tout en bas (après la dernière ligne — invisible avec des dizaines de lignes) ; cette barre, calée en bas de la
   fenêtre tant que le tableau est à l'écran, est synchronisée avec le conteneur dans les deux sens. Présentation seulement : aucune
   requête, aucune donnée ; masquée quand tout tient. Chargée par ao_liste.html seulement. */
(function () {
  var conteneur = document.querySelector(".tableau-conteneur"), tableau = document.getElementById("tableau-ao");
  if (!conteneur || !tableau) return;
  var barre = document.createElement("div"), interieur = document.createElement("div"), verrou = false;
  barre.className = "defilement-h"; barre.setAttribute("aria-hidden", "true"); barre.appendChild(interieur);
  conteneur.insertAdjacentElement("afterend", barre);
  function maj() {
    var deborde = conteneur.scrollWidth - conteneur.clientWidth > 1;
    interieur.style.width = conteneur.scrollWidth + "px";
    barre.hidden = !deborde;
    conteneur.classList.toggle("defilement-delegue", deborde);
    barre.scrollLeft = conteneur.scrollLeft;
  }
  barre.addEventListener("scroll", function () { if (verrou) return; verrou = true; conteneur.scrollLeft = barre.scrollLeft; verrou = false; });
  conteneur.addEventListener("scroll", function () { if (verrou) return; verrou = true; barre.scrollLeft = conteneur.scrollLeft; verrou = false; });
  window.addEventListener("resize", maj);
  if (window.ResizeObserver) { var obs = new ResizeObserver(maj); obs.observe(tableau); obs.observe(conteneur); }
  maj();
})();
