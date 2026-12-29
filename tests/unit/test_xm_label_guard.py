"""Garde des tests (ADR 0034 §5 et §7) : l'étiquette ``XM_DEMO`` n'est construite que dans une liste fermée de fichiers.

Un objet de test porte ``SIMULATED`` ; ``XM_DEMO`` n'apparaît que là où le test porte sur la provenance elle-même
(validateurs de contrats, stockage, adaptateur MetaTrader5, séparation des provenances) ou là où le contrat l'exige
(preuves d'un certificat de qualification, campagne d'expériences en démo). Ajouter un fichier à la liste demande une
justification dans la revue de coordination.
"""

from __future__ import annotations

import io
import tokenize
from pathlib import Path

import pytest

pytestmark = pytest.mark.unit

TESTS = Path(__file__).resolve().parents[1]
SELF = Path(__file__).resolve().relative_to(TESTS).as_posix()  # le détecteur nomme l'étiquette qu'il cherche

ALLOWED: dict[str, str] = {
    "contract/test_contracts_v2.py": "matrice mode × provenance des contrats v2 (ADR 0034)",
    "contract/test_lab_contracts.py": "validateurs des contrats du laboratoire",
    "contract/test_global_budget_and_portfolio.py": "ExperimentCampaign reste XM_DEMO par contrat",
    "unit/test_provenance_separation.py": "barrières de séparation des provenances",
    "unit/test_agent_decision_origins.py": (
        "refus d'une option quand le dossier ou la preuve de l'option vient de l'historique externe : l'autre porte "
        "XM_DEMO, seule provenance qui fait voir l'oubli de l'une des deux ; objets fictifs en mémoire"
    ),
    "factories.py": "certificat de qualification : preuves XM seulement, par contrat",
    "integration/test_pg_schema.py": "contraintes de provenance de la base",
    "integration/test_pg_environment.py": "garde de provenance selon le type de la base (ADR 0034 § 3, migration 0003)",
    "integration/test_pg_part_a_provenance.py": "gardes propres à deux tables (ADR 0048) : étiquette XM refusée",
    "unit/test_lab_data.py": "lecture du magasin filtrée par provenance XM",
    "unit/test_lab_exposures.py": "expositions de données non simulées (ADR 0035 § 2.7)",
    "unit/test_lab_sealed_days.py": (
        "jours scellés : un instantané ou un import XM_DEMO est refusé après la période de recherche, provenance "
        "elle-même ; barres fictives, catalogue temporaire, jamais présentées comme une mesure"
    ),
    "unit/test_lab_backtest_xm.py": (
        "paramètres d'instrument tirés d'une SymbolSpec XM ; hypothèses déclarées refusées sur historique XM "
        "(plan 2.3, condition 2)"
    ),
    "unit/test_lab_histo_report.py": (
        "paramètres tirés du rapport HISTO-XM : seul un rapport XM_DEMO donne des caractéristiques XM, provenance "
        "elle-même ; rapports fictifs, objets en mémoire, jamais présentés comme une mesure"
    ),
    "unit/test_lab_declared_costs_xm.py": (
        "voie exploratoire à coûts déclarés, réservée aux barres XM_DEMO : provenance elle-même ; barres fictives, "
        "objets en mémoire ou dossier temporaire, jamais présentés comme une mesure"
    ),
    "unit/test_lab_swap_mode_zero.py": (
        "mode de swap 0, voie à coûts déclarés réservée aux barres XM_DEMO : provenance elle-même ; barres fictives, "
        "objets en mémoire ou dossier temporaire, jamais présentés comme une mesure"
    ),
    "unit/test_lab_exploratory_file_xm.py": (
        "rapport exploratoire en fichier, format réservé aux barres XM_DEMO à coûts déclarés : provenance elle-même ; "
        "barres et trades fabriqués, dossier temporaire, jamais présentés comme une mesure"
    ),
    "unit/test_mt5_adapter.py": "l'adaptateur déclare XM_DEMO pour le seul paquet officiel",
    "demo/test_mt5_readonly.py": "terminal de démo réel (jamais en CI)",
    "unit/test_provenance_receipt.py": "reçu de provenance XM : un reçu fabriqué ou une étiquette ne prouvent rien",
    "unit/test_market_store_receipts.py": "ligne XM sans reçu valide jamais écrite dans le magasin (jalon 1.5)",
    "integration/test_collect_startup.py": "démarrage de la collecte selon le type d'une vraie base (jalon 1.5)",
    "integration/test_lab_admission_xm_origin.py": (
        "règle de la base (migration 0021) : des preuves XM_DEMO sont admises, mêlées au simulé refusées, provenance "
        "elle-même ; jeu et trades inventés, base jetable, jamais présentés comme une mesure"
    ),
    "unit/test_risk_provenance.py": (
        "Risk Engine : un prix dont la provenance diffère de l'intention, du mode ou du type de la base est refusé "
        "(jalon 1.6)"
    ),
    "unit/test_lab_validation_decision.py": (
        "qualification prospective XM (jalon 2.4) : seul cas positif SUPPORTED et refus (historique XM, étiquette sans "
        "exécution prospective, EXTERNAL_HISTORICAL, SIMULATED, prudence absente ou inconnue) ; objets en mémoire, "
        "jamais écrits (décision du propriétaire du 2026-12-08, revue de coordination)"
    ),
    "unit/test_strategies_acceptance.py": (
        "recette technique : un contexte XM_DEMO sur des barres SIMULATED est refusé (StrategyDataError), provenance "
        "elle-même"
    ),
    "unit/test_strategies_execution_anchor.py": (
        "trend-breakout 1.1.0 : une cotation d'une autre provenance qu'une intention XM_DEMO est refusée "
        "(StrategyDataError), provenance elle-même ; objets en mémoire, jamais écrits (revue de coordination du "
        "2026-12-17)"
    ),
    "unit/test_lab_histo_xm_import.py": (
        "import HISTO-XM : un manifeste XM_DEMO aux étiquettes sim-… (compte ou source de prix) est refusé, "
        "provenance elle-même ; fichiers fictifs, rien n'est enregistré (revue de coordination du 2026-12-20)"
    ),
    "unit/test_lab_histo_xm_symbol.py": (
        "import HISTO-XM : le nom exact déclaré pour le compte et le manifeste de version 2 sont exigés d'un jeu "
        "XM_DEMO comme d'un jeu simulé, provenance elle-même ; fichiers fictifs, catalogue temporaire"
    ),
    "unit/test_api_observation_report.py": (
        "lecteur du rapport D11 : la provenance XM_DEMO d'un rapport réel est admise ; le rapport du test est fictif "
        "et n'est jamais présenté comme une mesure (RACCORD-A, revue de coordination du 2026-12-20)"
    ),
    "unit/test_mt5_histo_origin.py": (
        "lecture HISTO-XM : XM_DEMO et étiquettes du compte de démo A pour le seul paquet officiel, SIMULATED sinon ; "
        "barres inventées, seule la provenance est en cause"
    ),
    "unit/test_lab_gate2.py": (
        "porte 2 : le critère de source admet un résultat XM_DEMO et le rapport le dit en tête ; provenance elle-même, "
        "objets en mémoire, jamais écrits (revue de coordination du 2026-12-20)"
    ),
    "unit/test_lab_admission_guards.py": (
        "preuves d'une admission : un backtest XM_DEMO passe la porte 2 et l'admission, provenance elle-même ; barres "
        "fictives, dossier temporaire, jamais présentées comme une mesure"
    ),
    "unit/test_mt5_d12_origin.py": (
        "rapport D12 : XM_DEMO pour le seul paquet officiel, SIMULATED sinon (D12-1) ; le rapport du test est "
        "fictif et n'est jamais présenté comme une mesure"
    ),
    "unit/test_strategies_producer.py": (
        "refus de XM_DEMO par le producteur de simulation (ADR 0044, amendement 1) ; aucune donnée XM_DEMO n'est "
        "construite comme mesure"
    ),
    "unit/test_ops_observation_loop_origin.py": (
        "point d'entrée de la boucle d'observation : seul littéral de provenance passé, comparé à la valeur du "
        "contrat ; le banc attend SIMULATED (corrections avant lancement, point e)"
    ),
    "unit/test_lab_daily_export.py": (
        "journée D1 déclarée : une série ou un jeu XM_DEMO est refusé, provenance elle-même ; objets en mémoire, "
        "jamais écrits"
    ),
    "unit/test_api_simulation_chain.py": (
        "vocabulaire de provenance de l'API de lecture des écrans du MVP : XM_DEMO admis comme étiquette, XM_REAL "
        "refusé ; aucune donnée construite n'est présentée comme une mesure"
    ),
    "unit/test_lab_histo_xm_reread.py": (
        "refus, à la relecture, d'un jeu HISTO-XM XM_DEMO importé avant les contrôles d'import : provenance "
        "elle-même ; barres fictives, catalogue temporaire"
    ),
    "unit/test_lab_histo_xm_cut.py": (
        "import HISTO-XM avec une date de coupure : un manifeste fictif aux étiquettes XM_DEMO_LABELS, car C1 à C7 et "
        "la preuve H1, qui jugent le dossier entier, ne s'appliquent qu'à un jeu XM_DEMO ; provenance elle-même ; "
        "catalogue temporaire"
    ),
    "unit/test_cli_lab_import_histo_xm_demo.py": (
        "commande d'import HISTO-XM sur un manifeste XM_DEMO, le chemin de la vraie lecture : admis, puis refusé par "
        "un contrôle ; provenance elle-même ; barres fictives, catalogue temporaire"
    ),
    "contract/test_sources_contracts.py": (
        "contrat d'une source externe : chaque provenance de XM_ORIGINS est refusée, provenance elle-même ; aucun "
        "objet construit"
    ),
    "integration/test_pg_ui_grants.py": (
        "démarrage de l'API sur une vraie base : XM_ORIGINS donne les provenances admises d'une base OPERATIONAL, "
        "provenance elle-même ; aucune donnée construite"
    ),
    "unit/test_api_serve.py": (
        "commande de lancement de l'API : la provenance demandée par défaut est dans XM_ORIGINS, et jamais XM_REAL ; "
        "aucune donnée construite"
    ),
    "unit/test_lab_histo_h1_import.py": (
        "import HISTO-XM sous la règle H1 2.0.0 : manifeste aux étiquettes XM_DEMO_LABELS, provenance elle-même ; "
        "barres fictives, catalogue temporaire"
    ),
    "unit/test_mt5_clock_sources.py": (
        "heure d'un compte : une source qui déclare une provenance de XM_ORIGINS n'est datée qu'une fois son écart "
        "mesuré ; provenance elle-même ; courtier factice, aucune donnée construite sous cette étiquette"
    ),
    "unit/test_notify_order_messages.py": (
        "messages d'ordres : chaque provenance de DEMO_EXECUTION_ORIGINS a son libellé, provenance elle-même ; "
        "événements fictifs en mémoire, aucun message envoyé"
    ),
    "unit/test_lab_server_day_key.py": (
        "jour du serveur : témoins d'un historique XM et résultat prospectif, aides prises dans deux fichiers de cette "
        "liste ; barres fictives, dossier temporaire, jamais présentées comme une mesure"
    ),
    "unit/test_api_sentinel_balance_xm.py": (
        "solde sentinelle sur une base OPERATIONAL : photographie XM_DEMO, provenance elle-même ; montants inventés, "
        "objets en mémoire, jamais présentés comme une mesure"
    ),
}


FORMS: frozenset[str] = frozenset(
    {
        "XM_DEMO",
        "XM_ORIGINS",
        "XM_DEMO_LABELS",
        "ROOT_ORIGIN",
        "DEMO_EXECUTION_ORIGINS",
        "expected_xm_origin",
        "operational_origin",
        "xm_lab",
    }
)
"""L'étiquette, et les noms du code ou des essais qui la donnent sans l'écrire."""


def _xm_demo_tokens(source: str) -> int:
    """Nombre d'emplois de l'étiquette : un nom de ``FORMS``, ou une chaîne qui est exactement l'un d'eux. Les mentions
    dans un texte (docstring, commentaire) ne comptent pas."""
    count = 0
    for tok in tokenize.generate_tokens(io.StringIO(source).readline):
        if (tok.type == tokenize.NAME and tok.string in FORMS) or (
            tok.type == tokenize.STRING and tok.string.strip("'\"") in FORMS
        ):
            count += 1
    return count


def test_xm_demo_label_is_confined_to_the_closed_list() -> None:
    names = {path.relative_to(TESTS).as_posix(): path for path in TESTS.rglob("*.py")}
    offenders = sorted(
        name
        for name, path in names.items()
        if name not in {*ALLOWED, SELF} and _xm_demo_tokens(path.read_text(encoding="utf-8"))
    )
    assert not offenders, f"XM_DEMO construit hors de la liste fermée (ADR 0034 §5) : {offenders} ; utiliser SIMULATED"


def test_closed_list_has_no_stale_entry() -> None:
    stale = sorted(
        name
        for name in ALLOWED
        if not (TESTS / name).exists() or not _xm_demo_tokens((TESTS / name).read_text(encoding="utf-8"))
    )
    assert not stale, f"entrées inutiles de la liste fermée, à retirer : {stale}"


def test_the_detector_ignores_prose_but_sees_constructions() -> None:
    assert _xm_demo_tokens('"""texte : XM_DEMO ou SIMULATED"""\n# XM_DEMO\n') == 0
    assert _xm_demo_tokens("x = DataOrigin.XM_DEMO\n") == 1
    assert _xm_demo_tokens("x = DataOrigin('XM_DEMO')\n") == 1


@pytest.mark.parametrize(
    "source",
    [
        "from traderia.core.contracts.enums import XM_ORIGINS\n",
        "origins = sorted(enums.XM_ORIGINS)\n",
        "write_histo(directory, lines, **XM_DEMO_LABELS)\n",
        "origin = xm_snapshot.ROOT_ORIGIN[EnvironmentKind.OPERATIONAL]\n",
        "others = DEMO_EXECUTION_ORIGINS - {DataOrigin.SIMULATED}\n",
        "origin = expected_xm_origin(TradingMode.DEMO)\n",
        "origin = operational_origin(source, TradingMode.DEMO)\n",
        "descriptor, recorder, run = xm_lab(tmp_path)\n",
        "origins = getattr(enums, 'XM_ORIGINS')\n",
    ],
)
def test_the_detector_sees_the_label_given_by_another_name(source: str) -> None:
    assert _xm_demo_tokens(source) == 1


def test_the_detector_ignores_these_names_in_prose_and_inside_longer_ones() -> None:
    prose = ", ".join(sorted(FORMS))
    assert _xm_demo_tokens(f'"""{prose}"""\n# {prose}\n') == 0
    assert _xm_demo_tokens("MY_XM_ORIGINS = ROOT_ORIGIN_NAME\n") == 0
