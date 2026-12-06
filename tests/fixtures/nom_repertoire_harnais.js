// Harnais de test (Node, hors navigateur) du script static/nom_repertoire.js : DOM minimal de la fiche AO (champ readonly, bouton Copier,
// zone d'état) + presse-papiers simulé. Usage : node nom_repertoire_harnais.js <script.js> <mode> "<valeur du champ>"
// mode = clipboard (navigator.clipboard.writeText accepte) | clipboard-refus (writeText rejette → repli execCommand) | sans-clipboard
// Sortie JSON : texte/classe de l'état juste après le clic, texte reçu par writeText, nombre d'execCommand("copy"), preventDefault,
// journal focus/select (preventScroll), texte de l'état après 2 s. alert() et location.reload() lèvent une erreur (interdits).
const fs = require("fs"); const [,, script, mode, valeur] = process.argv;
const journal = [];
function element(id, props) { const l = {}; return Object.assign({ id, textContent: "", className: "", value: "", focus(o) { journal.push("focus" + JSON.stringify(o || {})); }, select() { journal.push("select"); }, setSelectionRange(a, b) { journal.push("range " + a + "-" + b); }, addEventListener(t, f) { (l[t] = l[t] || []).push(f); }, declencher(t, ev) { (l[t] || []).forEach(f => f(ev)); } }, props); }
const champ = element("nom-repertoire-valeur", { value: valeur }), bouton = element("nom-repertoire-copier"), etat = element("nom-repertoire-etat");
let execCopies = 0;
global.document = { getElementById: id => ({ "nom-repertoire-valeur": champ, "nom-repertoire-copier": bouton, "nom-repertoire-etat": etat })[id] || null,
                    execCommand: c => { if (c === "copy") { execCopies++; return true; } return false; } };
let recu = null;
Object.defineProperty(global, "navigator", { configurable: true, value: mode === "sans-clipboard" ? {} : { clipboard: { writeText: t => { recu = t; return mode === "clipboard-refus" ? Promise.reject(new Error("refus")) : Promise.resolve(); } } } });
global.window = global; global.alert = () => { throw new Error("alert interdit"); }; global.location = { reload() { throw new Error("reload interdit"); } };
new Function(fs.readFileSync(script, "utf8"))();
let submit = false, defaut = true; const ev = { preventDefault() { defaut = false; }, type: "click" };
bouton.declencher("click", ev);
setTimeout(() => {
  const apres = { etat_texte: etat.textContent, etat_classe: etat.className, recu, execCopies, defaut_empeche: !defaut, journal };
  setTimeout(() => { apres.etat_apres_2s = etat.textContent; console.log(JSON.stringify(apres)); }, 2100);
}, 10);
