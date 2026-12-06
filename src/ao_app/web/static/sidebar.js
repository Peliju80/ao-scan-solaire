/* Sidebar rétractable (21/09/2026) : état VISUEL seulement. Sans préférence, la largeur de la fenêtre décide (CSS : compacte sous
   1700 px). Le bouton « réduire / développer » force un état, mémorisé dans localStorage (clé ao_sidebar) — aucune route, aucune
   donnée serveur. Les liens de navigation, leurs href et le formulaire de déconnexion sont inchangés. */
(function () {
  var bouton = document.getElementById("sidebar-basculer"), racine = document.documentElement;
  if (!bouton) return;
  function compacte() {
    if (racine.classList.contains("sidebar-compacte")) return true;
    if (racine.classList.contains("sidebar-ouverte")) return false;
    return !!(window.matchMedia && window.matchMedia("(max-width: 1699px)").matches);
  }
  function maj() { bouton.setAttribute("aria-expanded", compacte() ? "false" : "true"); }
  bouton.addEventListener("click", function () {
    var etat = compacte() ? "ouverte" : "compacte";
    racine.classList.remove("sidebar-compacte", "sidebar-ouverte");
    racine.classList.add("sidebar-" + etat);
    try { localStorage.setItem("ao_sidebar", etat); } catch (e) {}
    maj();
  });
  window.addEventListener("resize", maj);
  maj();
})();
