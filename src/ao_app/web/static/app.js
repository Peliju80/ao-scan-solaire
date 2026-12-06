/* Actualisation légère de la progression d'une campagne (polling toutes les 3 s tant qu'elle est en cours).
   Aucune dépendance. Quand la campagne se termine, la page est rechargée une fois pour afficher le bilan complet. */
(function () {
  var bloc = document.getElementById("progression");
  if (!bloc || bloc.dataset.enCours !== "1") return;
  var id = bloc.dataset.campagne;
  var ETATS = { en_attente: ["○", "En attente", "neutre"], en_cours: ["●", "En cours", "encours"], termine: ["✓", "Terminé", "ok"],
                erreur: ["✕", "Erreur", "erreur"], non_lance: ["–", "Non lancé", "neutre"] };

  function n(v) { return (v === null || v === undefined) ? "—" : String(v); }
  function duree(s) { if (s === null || s === undefined) return "—"; s = Math.round(s); return s >= 60 ? Math.floor(s / 60) + " min " + String(s % 60).padStart(2, "0") + " s" : s + " s"; }
  function esc(t) { return String(t).replace(/[&<>"]/g, function (c) { return { "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;" }[c]; }); }

  function rendre(c) {
    var corps = document.getElementById("progression-lignes");
    if (corps) {
      corps.innerHTML = c.plateformes.map(function (p) {
        var s = p.stats || {}, e = ETATS[p.etat] || ["?", p.etat, "neutre"];
        var detail = p.message || p.derniere_etape || "";
        if (p.scan_id) detail += ' <a href="/campagnes/' + c.id + '#scan-' + p.scan_id + '">scan #' + p.scan_id + "</a>";
        var compte = (p.compte || "") + (p.connexion ? " · " + p.connexion : "");
        return '<tr class="etat-' + p.etat + '"><td class="nom">' + esc(p.nom) + '</td><td><span class="badge ' + e[2] + '">' + e[0] + " " + e[1] + "</span></td>" +
          '<td class="discret petit">' + esc(compte) + '</td>' +
          '<td class="num">' + n(s.examines) + '</td><td class="num">' + n(s.retenus) + '</td><td class="num">' + n(s.nouveaux) + "</td>" +
          '<td class="num">' + n(s.modifies) + '</td><td class="num">' + n(s.identiques) + '</td><td class="num">' + n(s.erreurs) + "</td>" +
          '<td class="num">' + n(p.requetes !== null && p.requetes !== undefined ? p.requetes : s.requetes) + "</td><td>" + duree(s.duree_s) + "</td>" +
          '<td class="discret detail">' + (p.message || p.derniere_etape ? esc(p.message || p.derniere_etape) : "") + (p.scan_id ? ' <a href="/campagnes/' + c.id + '#scan-' + p.scan_id + '">scan #' + p.scan_id + "</a>" : "") + "</td></tr>";
      }).join("");
    }
    var comptes = document.getElementById("comptes-plateformes");
    if (comptes) comptes.textContent = "Comptes plateformes : " + c.plateformes.filter(function (p) { return p.compte && (p.code === "aws" || p.code === "emp"); })
      .map(function (p) { return p.nom + " = " + p.compte + (p.connexion ? " (" + p.connexion + ")" : ""); }).join(" ; ");
    var bilan = document.getElementById("bilan");
    if (bilan && c.en_cours) bilan.innerHTML = '<p class="discret">' + c.nb_terminees + "/" + c.nb_total + " plateformes terminées · actualisation automatique toutes les 3 s.</p>";
    var attente = document.getElementById("attente-lanceur");
    if (attente && !c.demandee) attente.remove();
    var etat = document.getElementById("campagne-etat");
    if (etat) etat.textContent = c.etat.replace(/_/g, " ");
  }

  function tick() {
    fetch("/api/campagnes/" + id, { credentials: "same-origin", cache: "no-store" })
      .then(function (r) { if (r.status === 401) { window.location.href = "/connexion"; throw new Error("session"); } return r.json(); })
      .then(function (c) {
        rendre(c);
        if (c.en_cours) setTimeout(tick, 3000); else window.location.reload();
      })
      .catch(function () { setTimeout(tick, 6000); });
  }
  setTimeout(tick, 3000);
})();

/* Filtres automatiques du tableau des AO : select / case à cocher → envoi immédiat (GET, filtres conservés dans l'URL) ;
   champs texte / nombre → debounce (data-debounce, ms). Le curseur du champ texte est restauré après rechargement. */
(function () {
  var form = document.getElementById("filtres");
  if (!form || form.dataset.auto !== "1") return;
  var timer = null;
  function envoyer(champ) {
    try {
      if (champ && champ.type === "search") sessionStorage.setItem("ao_filtre_focus", champ.name + ":" + champ.selectionStart);
      else sessionStorage.removeItem("ao_filtre_focus");
    } catch (e) {}
    form.requestSubmit ? form.requestSubmit() : form.submit();
  }
  Array.prototype.forEach.call(form.querySelectorAll("select, input[type=checkbox]"), function (el) {
    el.addEventListener("change", function () { envoyer(el); });
  });
  Array.prototype.forEach.call(form.querySelectorAll("input[data-debounce]"), function (el) {
    var delai = parseInt(el.dataset.debounce, 10) || 400, initial = el.value;
    el.addEventListener("input", function () {
      clearTimeout(timer);
      timer = setTimeout(function () { if (el.value !== initial) envoyer(el); }, delai);
    });
    el.addEventListener("keydown", function (ev) { if (ev.key === "Enter") { ev.preventDefault(); clearTimeout(timer); envoyer(el); } });
  });
  try {
    var focus = sessionStorage.getItem("ao_filtre_focus");
    if (focus) {
      var nom = focus.split(":")[0], pos = parseInt(focus.split(":")[1], 10), champ = form.querySelector('[name="' + nom + '"]');
      sessionStorage.removeItem("ao_filtre_focus");
      if (champ) { champ.focus(); if (!isNaN(pos)) champ.setSelectionRange(pos, pos); }
    }
  } catch (e) {}
})();

/* Vue Clôturés : compteur de sélection, « tout sélectionner », bouton de suppression activé seulement si une case est cochée.
   La confirmation explicite (nombre d'AO) est rendue par le serveur avant toute suppression. */
(function () {
  var bouton = document.getElementById("bouton-supprimer");
  if (!bouton) return;
  var cases = document.querySelectorAll(".case-ligne"), tout = document.getElementById("tout-cocher"), nb = document.getElementById("nb-selection");
  function maj() {
    var n = 0;
    Array.prototype.forEach.call(cases, function (c) { if (c.checked) n++; });
    nb.textContent = n; bouton.disabled = n === 0;
    if (tout) tout.checked = n > 0 && n === cases.length;
  }
  Array.prototype.forEach.call(cases, function (c) { c.addEventListener("change", maj); });
  if (tout) tout.addEventListener("change", function () { Array.prototype.forEach.call(cases, function (c) { c.checked = tout.checked; }); maj(); });
  maj();
})();

/* Décisions manuelles dans le tableau des AO (21/09/2026) : N/A / À répondre / Déposé (exclusives) et Téléchargé (indépendant) →
   requête fetch vers /api/ao/<cle>/marque, mise à jour de la ligne (badges, boutons, colonne DCE), retrait de la ligne si le filtre
   courant ne l'inclut plus, compteurs des onglets actualisés — sans rechargement, sans perte de la position de défilement ni des
   filtres. États de suivi internes : rien n'est envoyé aux plateformes. Sans JavaScript, les boutons gardent leur POST classique. */
(function () {
  var tableau = document.getElementById("tableau-ao");
  if (!tableau || !window.fetch) return;
  var formLigne = document.getElementById("form-ligne");
  var LIBELLES = { na: "N/A", a_repondre: "À répondre", depose: "Déposé" };
  function csrf() { var c = formLigne && formLigne.querySelector('input[name="csrf"]'); return c ? c.value : ""; }
  function badge(classe, texte, titre) { var s = document.createElement("span"); s.className = "badge " + classe; s.textContent = texte; if (titre) s.title = titre; return s; }
  function rendreLigne(tr, etat) {
    tr.classList.toggle("na", !!etat.na);
    var marques = tr.querySelector(".marques");
    if (marques) {
      marques.innerHTML = "";
      if (etat.decision) marques.appendChild(badge("decision " + etat.decision, LIBELLES[etat.decision] || etat.decision));
      if (etat.telecharge) {
        marques.appendChild(badge("telecharge", "Téléchargé", "Dossier déjà récupéré (statut manuel)"));
        if (etat.telecharge_modifie_depuis) marques.appendChild(badge("attention", "modifié depuis", "L'AO a été modifié après le téléchargement : vérifier le dossier"));
      }
    }
    var dce = tr.querySelector("td.dce"); if (dce) dce.textContent = etat.telecharge ? "récupéré" : "—";
    var cle = tr.dataset.cle;
    Array.prototype.forEach.call(tr.querySelectorAll(".js-marque"), function (b) {
      var code = b.dataset.statut, actif = code === "telecharge" ? !!etat.telecharge : etat.decision === code;
      b.classList.toggle("actif", actif);
      b.setAttribute("aria-pressed", actif ? "true" : "false");
      b.dataset.action = actif ? "retirer" : "definir";
      if (code === "telecharge") {
        b.title = actif ? "Annuler le statut Téléchargé" : "Marquer le dossier comme déjà récupéré (ne télécharge rien)";
        b.setAttribute("formaction", "/ao/" + cle + "/telecharge" + (actif ? "/retirer" : ""));
      } else {
        b.title = actif ? "Retirer le statut " + LIBELLES[code] : "Marquer " + LIBELLES[code] + " (suivi interne : rien n'est envoyé à la plateforme)";
        b.setAttribute("formaction", "/ao/" + cle + "/decision/" + code + (actif ? "/retirer" : ""));
      }
    });
  }
  function rendreCompteurs(compteurs) {
    if (!compteurs) return;
    Array.prototype.forEach.call(document.querySelectorAll(".onglets a[data-onglet]"), function (a) {
      var c = a.querySelector(".compte"); if (c && compteurs[a.dataset.onglet] !== undefined) c.textContent = compteurs[a.dataset.onglet];
    });
  }
  function erreur(tr, texte) { var z = tr.querySelector(".erreur-action"); if (z) { z.textContent = texte; z.hidden = false; setTimeout(function () { z.hidden = true; }, 6000); } }
  tableau.addEventListener("click", function (ev) {
    var bouton = ev.target.closest ? ev.target.closest("button.js-marque") : null;
    if (!bouton) return;
    ev.preventDefault();
    var tr = bouton.closest("tr"); if (!tr) return;
    var boutons = tr.querySelectorAll(".js-marque");
    Array.prototype.forEach.call(boutons, function (b) { b.disabled = true; });
    var corps = new FormData();
    corps.append("statut", bouton.dataset.statut); corps.append("action", bouton.dataset.action);
    corps.append("filtres", tableau.dataset.filtres || ""); corps.append("csrf", csrf());
    fetch("/api/ao/" + tr.dataset.cle + "/marque", { method: "POST", body: corps, credentials: "same-origin", cache: "no-store" })
      .then(function (r) { if (r.status === 401) { window.location.href = "/connexion"; throw new Error("session"); } return r.json().then(function (j) { j._statut = r.status; return j; }); })
      .then(function (j) {
        if (!j.ok) { erreur(tr, j.erreur || "Échec de l'enregistrement — réessayez."); return; }
        rendreLigne(tr, j);
        rendreCompteurs(j.compteurs);
        if (!j.dans_vue) tr.remove();                                  // la ligne ne correspond plus au filtre courant
      })
      .catch(function () { erreur(tr, "Impossible d'enregistrer (réseau) — rien n'a été modifié, réessayez."); })
      .then(function () { Array.prototype.forEach.call(boutons, function (b) { b.disabled = false; }); });
  });
})();

/* Note (commentaire + couleur) de la fiche AO (21/09/2026) : enregistrement / suppression par fetch vers /api/ao/<cle>/note, sans
   rechargement. Le texte n'est jamais inséré en HTML (textContent / value seulement). Sans JavaScript : POST classique. */
(function () {
  var form = document.getElementById("form-note");
  if (!form || !window.fetch) return;
  var etat = document.getElementById("note-etat"), texte = document.getElementById("note-texte"), suppr = document.getElementById("note-supprimer");
  function message(t, classe) { if (etat) { etat.textContent = t; etat.className = "note-etat petit " + (classe || "discret"); } }
  function couleurChoisie() { var r = form.querySelector('input[name="couleur"]:checked'); return r ? r.value : ""; }
  function badgeNote(couleur, present) {
    var b = document.querySelector(".entete-fiche .badge.note");
    if (present) {
      if (!b) { b = document.createElement("span"); b.title = "Note enregistrée"; b.textContent = "Note"; var z = document.querySelector(".entete-fiche .badges"); if (z) z.appendChild(b); }
      b.className = "badge note " + (couleur || "sans-couleur");
    } else if (b) b.remove();
  }
  form.addEventListener("submit", function (ev) {
    var action = (ev.submitter && ev.submitter.value) || "enregistrer";
    ev.preventDefault();
    var corps = new FormData();
    corps.append("texte", texte ? texte.value : ""); corps.append("couleur", couleurChoisie()); corps.append("action", action);
    corps.append("csrf", (form.querySelector('input[name="csrf"]') || {}).value || "");
    message("enregistrement…");
    fetch("/api/ao/" + form.dataset.cle + "/note", { method: "POST", body: corps, credentials: "same-origin", cache: "no-store" })
      .then(function (r) { if (r.status === 401) { window.location.href = "/connexion"; throw new Error("session"); } return r.json(); })
      .then(function (j) {
        if (!j.ok) { message(j.erreur || "Échec de l'enregistrement — réessayez.", "alerte"); return; }
        if (texte) texte.value = j.texte || "";
        Array.prototype.forEach.call(form.querySelectorAll('input[name="couleur"]'), function (r) { r.checked = r.value === (j.couleur || ""); });
        var presente = !!(j.texte || j.couleur);
        if (suppr) suppr.disabled = !presente;
        badgeNote(j.couleur, presente);
        message(j.message + (j.mis_a_jour_le ? " (" + j.mis_a_jour_le.replace("T", " ").slice(0, 16) + ")" : ""), "ok-txt");
      })
      .catch(function () { message("Impossible d'enregistrer (réseau) — rien n'a été modifié, réessayez.", "alerte"); });
  });
})();
