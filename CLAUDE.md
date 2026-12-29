# Aero Challenge Designer – projekt pro ŠKODA Aero Challenge V

Desktopová aplikace (Python, PySide6 + PyVista/VTK, gmsh pro STEP) pro návrh karoserie modelu auta a jeho
chladicí soustavy (vzduchové kanály k heatboxu) a pro CFD výpočty chlazení a celého auta v tunelu na clusteru Chronos
(ANSYS Fluent).
Uživatelské rozhraní i komentáře v kódu jsou **česky**. Tým je studentský (VUT FSI).

- Spuštění: `.venv\Scripts\python -m aero_designer` (nebo zástupce / `Spustit Aero Challenge Designer.pyw`).
- Instalace u ostatních: `Instalace Aero Challenge Designer.pyw` (tkinter, jen standardní knihovna).
- Repozitář: veřejný GitHub `jirkajirka6565/aero-challenge-designer`, větev `main`. Aplikace se aktualizuje sama
  (`aero_designer/updater.py`: git fetch při startu a každých 30 min). Vydání: `publikovat.bat` nebo commit + push.
  Vývojářský počítač má soubor `.dev` – tam se nic samo nepřepisuje.

## Souřadnice a jednotky
mm; x podélně (**předek auta = −x**), y příčně (levý bok −y, pravý +y), z nahoru.

## Struktura (`aero_designer/`)
| Modul | Co dělá |
|---|---|
| `platform_step.py` | Načtení platformy ze STEP (gmsh), kategorie dílů, odvozené rozměry. **Heatbox se vždy nahradí** podrobným modelem `resources/heatbox_full.stp` (hotend, dráty, šroub; vnitřní díly mají `Part.inner=True`). **Interiér se vždy nahradí** aktuálním modelem `resources/interier.stp` (KOPYTO_FINAL z 20. 12. 2026, `_replace_interior`: střed v x, y a dno jako interiér platformy). |
| `geometry.py` | Parametrická karoserie: boční obrys, půdorys, průřezy, podběhy; `Design` (návrh), `body_key()` pro paměť odvozených tvarů, sklony zádě (`tail`, `gentle_tail`). Podrobnosti v oddílech Boční obrys a Průřezy, konec karoserie a odtržení proudu. |
| `channels.py` | Kanály (trubice): osa, rámce, průřezy, NACA sání, zrcadlení, napojení na otvory heatboxu (`heatbox_ports`), přepážka mezi kanálem a jeho zrcadlem, když se u osy auta jen dotýkají (`divider`). Sestavené kanály se pamatují (`_BUILT`). |
| `model.py` | Projekt `.acd` (JSON), modely, historie kroků se odbočkami, rozpracované změny, undo/redo. |
| `editor2d.py`, `viewport3d.py`, `widgets.py`, `mainwindow.py` | 2D editor (Bok / Půdorys / Čelo; meze bodů obrysu `move_side_point` / `side_bounds` a půdorysu `move_plan_point` / `plan_limit`, ostré hrany průřezů `set_sharp` / `set_link`), 3D pohled, panely, hlavní okno. |
| `rules.py` | Kontrola geometrických pravidel soutěže (rozměry, kola, interiér, heatbox, kanály). |
| `cut.py` | Vyříznutí kanálů z karoserie (implicitní pole), NACA rampa. Zobrazení `cut()` = přibližná pole s přesahem stěn (síť neuzavřená). Export STL `closed_body()` = přesná vzdálenost od sítí (VTK), zjemnění karoserie u řezu, sešití švů (`stitch`) → uzavřená síť (ověřeno na všech projektech; neuzavře se jen kanál, který vede sám přes sebe). Hrdla sání, která se překrývají, se ořežou navzájem (sání a jeho zrcadlo rovinou souměrnosti, `_twins`) a ústí zapuštěné pod střechu dostane stěnu i v karoserii (`_mouth`). Vnější stěna hrdla sahá do půlky kanálu, a když tam ještě vyčnívá z karoserie, tak daleko, dokud se neschová 0,5 mm pod povrch (`with_neck`; používá ji i kontrola pravidel a zjemnění sítě). |
| `experiments.py` | Krok Experimenty: vířiče (velikost z mezní vrstvy `size`, umístění `evaluate`, návrh řady `suggest`, vložení do uzavřené sítě `add_vanes`) a vzduchové clony (`make_curtain`). Počítá se ve vlákně a pamatuje; okno se ptá jen na hotové (`ready`). Oddíl Experimenty. |
| `exp_panel.py`, `exp_cfd.py` | Panel kroku Experimenty; buňky na vířičích (`vane_cell`) a místa s jemnější sítí za nimi, u clony a u ústí kanálů (`zones`, `mouths`). |
| `cowl.py` | Vyhlazení sání do konce zádě: oblá obruba sacího hrdla a hřbet za ním (`build`, `Cowl`). Do karoserie ho vloží `cut._cowl_parts`. Oddíl Experimenty. |
| `pose.py` | Poloha a otočení heatboxu / interiéru v návrhu. |
| `collision.py` | Kolize heatboxu, interiéru a podvozku (deska, držáky, kola s nápravami): přesná znaménková vzdálenost od sítí (mřížka trojúhelníků + pseudonormály, vnitřek z paprsků), heatbox = plná krychle + šroub. Posun / otočení dílu se zastaví v dotyku (přesah `TOL` 0,1 mm), při tažení klouže; `resolve` odsune díl z kolize, `default_layout` = výchozí rozmístění nového modelu (interiér uprostřed mezi koly, zvednutý nad držáky náprav, heatbox hned za ním). Staví se na pozadí po načtení platformy (~3 s). |
| `interior.py` | Povrch interiéru proti karoserii: vůle v řezech po 1 mm (`Slices.clearance`) a část, která vyčnívá (`outside`, ve 3D červeně). |
| `fairing.py` | Automatická oprava, aby se interiér vešel do karoserie (`fit_interior`, tlačítka Opravit). Oddíl Interiér v karoserii, podélné čáry a oblá příď. |
| `nose.py` | Zaoblení a zjemnění přídě (`soft_nose`, tlačítko Zaoblit a zjemnit příď) a poloměry jejích hran (`edges`). |
| `cooling_cfd.py`, `cfd_heatbox.py` | Geometrie pro CFD vnitřního proudění: stěny kanálů, vstupy/výstupy, skořepina heatboxu, vnitřní díly (`inner_parts`: hotend, dráty, šroub), bod tekutiny (`fluid_point`), vlastnosti vzduchu (`air_props`). |
| `cfd_batch.py`, `cfd_send.py`, `cluster.py`, `remote/` | Dávky na cluster Chronos (SSH/SFTP), stav uzlů a náhrada obsazených (`node_status`, `replace_busy`), skripty Fluent Meshing (`mesh.py`) a solveru (`solve.py`), `run_item.sh`, `worker.sh`. |
| `cfd_rerun.py` | Přepočet stažených výsledků s novým heatboxem: z dávky vezme `geometry/system.stl` (stěny kanálů, vstupy, výstupy) a polohu heatboxu (`hb_frame`, u starších dávek ze skořepiny ve STL), heatbox nahradí současným modelem a připraví novou tepelnou dávku (`batch["source"]`, `case["source"]`). Tlačítko Přepočítat s novým heatboxem v Nastavení, dialog `cfd_send.RerunDialog` (návrhy, rychlosti, síť, uzly). Tlačítko **Přepočítat** v Odeslání (`recompute`, jen dávky s novým heatboxem – `batch_compatible`): stejná dávka znovu jako nová dávka (`source.kind = "prepocet"`) se stejnými návrhy, rychlostmi, nastavením a sítí, ale s aktuálním heatboxem, skripty i jejich parametry; nová síť i výpočet, původní výsledky zůstanou. |
| `cfd_test.py` | Testovací dávka (tlačítka **Testovací dávka** a **Stáhnout výsledek testu** v Odeslání): první zaškrtnutý návrh na prvním zaškrtnutém volném uzlu, hrubá síť, jedna rychlost (35 m/s), zkrácený ustálený výpočet (300 iterací) a krátký dopočet (τ/20, okno 0,5 τ vynuceně prodloužené na 1,5 τ, ve 3. kroku průměru umělá divergence → obnova ustáleného řešení ze zálohy a opatrné opakování; `TEST` v solve.py, ~1 h, limity MESH_TIMEOUT 2 h, SOLVE_TIMEOUT 4 h). Na clusteru `~/SKODA/_test/<id>/`, lokálně `cfd_tests/<id>/` (není v gitu ani ve Výsledcích): `cluster/` stažené logy, summary.json, `probe.json` (co Fluent umí a jak je nastaven po nastavení, po přepnutí do času, po nastavení dopočtu a na konci), `env.txt` (uzel, jádra, Fluent, numpy, limity, zátěž), exporty; `report.txt` vyhodnocení (OK / POZOR / CHYBA). Podklad pro rozbor před ostrou dávkou. |
| `cfd_results.py` | Tab Výsledky: stažení, srovnání (tepelné: Q, G, h̄, ε, T výstupu, Q/D; starší průtokové: K, φ, ṁ, u ve středu HB) jako sloupce nebo Paretova fronta, řezy heatboxem (i teplota; přepínač Síť výpočtu, lupa a kolečko myši), mapa tepelného toku po hotendu, proudnice (rychlost / teplota). |
| `car_cfd.py` | CFD celého auta v tunelu: nastavení (`default_setup`, `merged_setup`), vzduch, oblast tunelu (`tunnel_box`), geometrie pro síťovač (`build_geometry`), rozdělení vztlaku na nápravy (`split_lift`), stabilita, body. |
| `car_batch.py` | Dávky aut: výběr z otevřeného projektu, sítě a iterace (`MESH_PRESETS`, `ITER`, otisk velikostí sítí `recipe`), odhad počtu buněk konkrétního auta (`mesh_cells`), času a paměti (`estimate`), rozdělení uzlů mezi výpočty (`plan`) a rychlosti počítané zároveň (`SPLIT_FROM`), složka auta pro cluster (`prepare_item`), odeslání, stav, dopočítání; Test simulací (`prepare_test`) a Convergence study (`prepare_study`, sítě `study_jobs`). Nahrání, workery a stahování jsou společné s `cfd_batch.py` (`batch["kind"] = "auto"`). |
| `car_eval.py` | Vyhodnocení aut bez GUI: stav auta v dávce, síly a jejich nejistota (`mean_error`), stabilita, chlazení, body, průběh po iteracích, průtok kanály; `mixed` = proč zaškrtnutá auta nejdou přímo srovnat (jiná síť nebo nastavení). |
| `car_test.py` | Test simulací: stažení testu nebo studie (`fetch`) a report (`evaluate`: tabulka zadáno × ve Fluentu, síť, síly, teplo, paměť, čas) do `report.txt` a `report.json`; napíše i to, jestli se může spustit Convergence study (`no_study`) a na kolika uzlech výpočet opravdu běžel (`pair`) a jestli funguje opatrné opakování po divergenci (`careful`). Po změně vyhodnocení testu nebo studie zvýšit `EVAL`: krok CFD pak starší report sám obnoví ze stažených podkladů (`renew`). |
| `car_study.py` | Convergence study: stejné auto na třech nebo čtyřech sítích při 35 m/s, řád konvergence, odhad bez chyby sítě a nejistota (GCI), která síť stačí. |
| `car_panel.py` | Krok CFD, záložka **Nová simulace**: `CarStep` (společný stav a práce ve vláknech: odeslání dávky, testu a studie, stažení), `CarList`, `ChronosPanel`, `CarSetupPanel`. |
| `car_testbox.py` | Box nad Chronosem (`TestBox`): tlačítka Test simulací a Convergence study, stažení, otevření vyhodnocení a tabulka průběhu (`RunTable`; texty řádků dává `run_state`, závěr `_note`). |
| `car_results.py` | Krok CFD, záložka **Vyhodnocení výsledků**: `Results` (dávky, zaškrtnutá auta, zobrazené auto, stažení, Spustit / dopočítat, Zastavit, smazání), vlevo `BatchList` a `BatchBox`, vpravo `ResultPanel` (čísla auta, co kreslit ve 3D), stránka `BatchPage` (stav dávky, vyhodnocení testu nebo studie, záznam práce). |
| `car_scene.py` | Výsledky ve 3D okně místo auta z projektu (`CarScene`): barvy na povrchu, řezy (veličina, síť výpočtu nebo obojí), proudnice. Data vrstvy připraví `Layer.ask` ve vlákně, při tažení posuvníku se kreslí i mezistavy; stupnice `Legend` ukazuje i hodnotu pod kurzorem. |
| `car_sep.py` | Odtržení proudu na povrchu auta: směr a velikost smykového napětí → drží / slábne / teče zpátky, místa odtržení, šipky, čára odtržení a zpětný proud v prostoru. Oddíl CFD celého auta, Odtržení proudu ve 3D. |
| `car_flow.py` | Proud uložený výpočtem na mřížkách (`flow_<případ>.npz`): hodnoty v bodech, proudnice, které neprojdou stěnou (`Walls`; kam až se nakreslí, řídí `Lines.show`), řez v libovolné poloze, kontrola proti řezu ze sítě (`compare_slice`). Uložené roviny sítě výpočtu (`cuts`, `cut`). |
| `car_charts.py` | Stránky místo 3D okna: Srovnání, Průběh, Řezy, Kanály; graf studie `ConvergenceChart` na stránce Dávka. Grafy mají rozměry v pixelech a kreslí se, až když jsou vidět; barvy v `COL`. |
| `pareto.py` | Paretova fronta: výpočet (`front`, `beaten_by`) a graf `FrontChart` (jména bodů bez překrývání, bublina s důvodem, klik vybere návrh). Společné pro Srovnání aut a okno CFD chlazení. |
| `remote/car_mesh.py`, `remote/car_solve.py` | Síť a výpočet auta (na clusteru se jmenují `mesh.py`, `solve.py`). Společné funkce se při generování vkládají z úseků `# --- BLOK jméno` … `# --- KONEC BLOKU jméno` v `mesh.py` a `solve.py` (řádek `#@@BLOK solve.py:teplo@@`) – změna bloku platí pro oba druhy dávek. |
| `cooling_import.py`, `inventor_io.py` | Import chladicí soustavy z Inventoru / STEP do kanálů. |
| `updater.py`, `shortcuts.py`, `local_settings.py` | Aktualizace, zástupci, nastavení jen pro tento počítač (QSettings). |

## CFD chladicí soustavy (současný stav – tepelný výpočet, fáze 1)
- Vnitřní proudění **s přenosem tepla**: vstupy (otvory v karoserii) → kanály → heatbox s hotendem → výstupy.
  Vnější obtékání počítá zvlášť krok CFD (oddíl CFD celého auta v tunelu).
- Okrajové podmínky: vstup celkový tlak `p0 = Cp0·q` a celková teplota T∞ (`air_T`), výstupy statický tlak (Cp
  výstupu) a zpětný proud T∞, rychlosti 25/35/45 m/s (rychlost měření chlazení pravidla neuvádějí). Zóna `hotend`
  (blok + patrona + snímač) má pevnou teplotu `hot_T` = 60 °C; `hb_wires`, `heatbox` a kanály jsou adiabatické.
  k-ω SST + energie, Coupled, vzduch konstantní: ρ při T∞, μ a λ při teplotě filmu (T∞ + T_bloku)/2.
- Šroub M5 (ISO 4017, celozávitový, zašroubovaný v závitu bloku) je **žebro**: rozdělen na `hb_bolt_top` (volný
  konec, L ≈ 16 mm) a `hb_bolt_bot` (konec v podlaze z PLA, L ≈ 14,6 mm). V CFD mají jeho povrchy teplotu bloku a
  solver zapíše teplo každé zóny (`thermal.q_zones`, `area_zones`); vedení oceli se započítá ve vyhodnocení
  (`cfd_results.fin_heat`: h = Q_iso/(A·ΔT), η = tanh(m·Lc)/(m·Lc), průřez = napěťový průřez 14,2 mm²). Platí, protože
  Bi ~ 0,01. Materiál v Nastavení (`setup["bolt"]`: ocel 45 / nerez 16 W/(m·K) / adiabaticky). Q = hotend + šroub;
  η pro ocel při h 100–200 W/(m²K) ≈ 0,82–0,70. Dokonalý kontakt v závitu = spíš horní odhad tepla šroubu.
- Geometrie (`cfd_heatbox`): skořepina má otvory jen u napojených kanálů; dutina je o `SEAL` = 0,4 mm menší, takže
  konce trubiček a drátů (0,3 mm od stěny) a matka šroubu zasahují do stěny – otvory pro dráty jsou zacelené a
  nevzniknou tenké mezery. Vnitřní díly jsou oříznuté na dutinu + 1 mm. Bod tekutiny = bod dutiny nejdál od
  těles a stěn (střed dutiny leží v bloku).
- Síť (`MESH_PRESETS`): celá soustava `size`; hotend a vodivý šroub jemněji (`hot`, standard 0,15–0,5 mm, s mezní
  vrstvou); dráty (a adiabatický šroub) (`obst`) bez mezní vrstvy (`"bl": False` v PARTS – ve FTM má úloha seznam stěn až po prvním Execute, proto `scope_bl` v
  `mesh.py` překážky vyřadí dodatečně a zapíše `bl_zones` do mesh_info). Omezení mezní vrstvy (`scope_bl`, přepínač `SCOPE_BL`) je **vypnuté**: v první tepelné dávce (15. 12. 2026) nejdřív spadly všechny sítě („value(s) not provided: Zones“) a po opravě Fluent přijal GrowOn `selected-zones`, ale prizmata nevytvořil nikde (0 klínových buněk, y+ hotendu 4–7, max ~25) – vrstva teď roste na všech stěnách včetně drátů. Spustit / dopočítat nahraje znovu počítaným návrhům aktuální mesh.py, solve.py a run_item.sh (`refresh_item_scripts`). Globální min. velikost = nejmenší místní.
  Mezní vrstva standard 0,010 mm × 16 (×1,2, celkem 0,87 mm), jemná 0,006 × 19. Změřeno na 22 starších výpočtech
  (0,015 mm, 35 m/s): y+ kanálů p99 ≤ 1,4, heatboxu ≤ 1,3; proud dopadá na hotend ~33 m/s → pro přestup tepla
  jemnější první vrstva. Solver zapisuje y+ po skupinách stěn (`cases[].yplus`), Výsledky varují při y+ hotendu > 3.
  Starší sítě: 17 z 26 potřebovalo opakování se stair-step prizmaty (min. ortogonální kvalita pak 0,04, jinak ~0,1).
  Dávka s mezní vrstvou (19. 12. 2026): 2,8–5,3 mil. buněk, 75–80 % prizmat, y+ hotendu průměr 0,2–0,4 (max do ~8
  v místech stair-step), 18 z 27 sítí přes stair-step; Q vyšlo o 5–14 % nižší než bez mezní vrstvy (y+ 4–7).
  FTM s mezní vrstvou někdy pojmenuje část vnitřních stěn prizmat po stěně (`hotend.1:40736`, typ interior) –
  `solve.py` `zones_for` vnitřní plochy vynechá (jinak spadne nastavení teploty hotendu). Buňky s kvalitou < 1e-4 FTM
  smaže a jejich stěny dá jako symetrii (`_faces2deleted_cells-*`, desítky ploch) – `solve.py` jen upozorní.
  `mesh.py` píše `mesh_info.json` absolutní cestou (po opakování objemové sítě s Revert relativní soubor chyběl);
  `run_item.sh` bere hotovou síť i podle `>> HOTOVO` v log.mesh.
- Známá zjednodušení fáze 1: sálání bloku 0,03–0,5 W (podle emisivity) se nepočítá, vztlak zanedbatelný (Ri < 0,01),
  konstantní hustota (Ma < 0,18), vzduch kolem šroubu se v CFD ohřívá jako od povrchu s teplotou bloku (vliv < 1 %).
- Ustálení: průtok + teplo hotendu (`tol_q` 0,5 %) + energetická bilance (2 %, po 2× min. iterací jen zápis).
  Nestacionární dopočet jen kvůli proudění (nesouměrnost, nasávání, neustálený průtok); Q se průměruje v čase.
  S mezní vrstvou se dopočet v 8 z 21 návrhů divergoval (vnitřní iterace kroku divergovaly, rostlo zpětné proudění na
  výstupech, pak průtok 1e18 / NaN) – `solve.py` proto před dopočtem uloží data (`steady_<případ>.dat.h5`), po každém
  kroku hlídá průtok a teplo (`TRANSIENT["diverge"]` 35 %), po divergenci obnoví ustálené řešení a zkusí jednou
  opatrněji (`TRANSIENT["retry"]`: krok ½, 15 iterací, omezený 2. řád, explicitní relaxace 0,5, náběh 0,5 τ, okno od 2 τ,
  v časovém rozpočtu `budget_s` 20 h); když diverguje i tak, platí ustálený výsledek (`cases[].transient_failed`).
  `"diverged": true` = ani ustálené řešení nešlo obnovit. Aplikace (`cfd_results.effective_case`) u starších
  divergovaných výsledků vezme ustálené hodnoty z `cases[].steady` (řezy, hotend, proudnice z nich nezobrazí); Spustit /
  dopočítat divergované hotové návrhy spočítá znovu (`retry_items`, `bad` ve stavu dávky = průtok nebo Q NaN, průtok
  ≥ 1e10 nebo diverged v summary.json). Ustálené Q bývá o 0–6 % nižší než časový průměr.
- **Dávka 19. 12. 2026 – konečný stav (staženo 20. 12.):** 20 z 27 hotových, 7 spadlo (c1_wide, c2, c3, c3_2,
  import_dlouha_side, model_c, model_c_wide) při Spustit / dopočítat se skripty 795148d: dopočet divergoval (SIMPLE,
  6 it.), obnova ustáleného řešení na Chronosu fungovala, ale opatrné opakování spadlo na „p_v_controls is currently
  inactive“ – explicitní relaxace existuje jen pro Coupled a PyFluent hlásí neaktivní položku výjimkou při `getattr`.
  Jejich ustálené výsledky zůstaly z 1. kola v summary.json (stav steady_fallback). Oprava: `_attr` (child / path
  vrátí None místo výjimky, zapíše jednou do logu), `safe_transient` / `safe_restore` (chyba v dopočtu = neúspěšný
  pokus jako divergence, v logu i traceback, `transient_failed[].error`), před dopočtem se ustálený výsledek zapíše
  do summary.json (`transient_running`; když Fluent spadne nebo ho ukončí limit, Výsledky ho ukážou jako ustálený, stav
  `crashed`). Ověřeno na napodobenině Fluentu (starý skript tam spadne stejně, nový ne). Divergovalo jen 8 sítí se
  stair-step prizmaty (z 18), z 9 normálních žádná; u 5 z nich ulétlo teplo (28–134 W, Fluent v tisících buněk omezoval
  teplotu), u model_a_platforma průtok 1e94 (staré skripty bez hlídání). Prizmata padají na hraně výstupu („Prism
  retriangulation failed“, „Imprint zone … extends outside target zone“ výstupu) – šikmo seříznutý konec kanálu.
- **Numerika dopočtu (od 20. 12. 2026):** Fluent 2025 R1 při přepnutí do času sám změní spřažení p-v z Coupled na
  SIMPLE (v logu „Pressure-Velocity Coupling scheme is set to SIMPLE“). Všechny dopočty do 19. 12. 2026 proto běžely
  se SIMPLE a 6 iteracemi na krok, reziduum kontinuity v kroku kleslo jen ~1,2× (kroky nedopočítané, průměr jen
  orientační; Výsledky to u nich píší v upozornění). `run_transient` teď po přepnutí znovu nastaví Coupled (`pv_scheme`,
  zapíše se do `cases[].transient.pv_scheme`) s explicitní relaxací 0,75 a 10 iteracemi na krok (když Coupled nejde,
  SIMPLE s 20 iteracemi). Okno průměru je nejméně `window` τ a prodlužuje se po 1 τ, dokud se průměr průtoku nebo
  tepla mezi polovinami okna liší o víc než `avg_tol` 1 %, nejvýš na `window_max` 8 τ a jen v časovém rozpočtu
  (`window_tau`, `avg_converged`). Krok τ/40, τ/80 (výchozí) nebo τ/160 je v Nastavení (`setup["transient"]["steps_per_tau"]`).
  Pokles reziduí v kroku počítá aplikace z výpisu iterací v log.solve (`cfd_batch.step_residuals`; v journalu `session.monitors` nemá žádné sady). Spustit / dopočítat
  u starších dávek bere numeriku dopočtu z aktuální verze (`cfd_batch._refresh_transient`; z dávky jen mode, window,
  steps_per_tau). Coupled ~12 s/iteraci (4 mil. buněk, 12 jader): dopočet τ/80, 1 + 3 τ ≈ 10 h (dřív se SIMPLE ~2,5 h).
  Plán ověření: studie τ/40 proti τ/80 na O1_up, O2_up, C1_up; když se Q liší < 1–2 %, výchozí krok τ/40.
  Každý výpočet teď zapíše i čas na iteraci (`cases[].s_per_iter`, `transient.s_per_iter`), spřažení hned po přepnutí
  do času (`transient.pv_after_switch`) a stav po každé obnově ustáleného řešení (`cases[].restore`: průtok a Q proti
  ustálenému – kontrola, že `read_dat` vrátí stejné řešení). Před ostrou dávkou s novými skripty spustit Testovací dávku.
  **První testovací dávka (20. 12. 2026, Model A, hrubá síť 0,64 mil. buněk, n03, 38 min):** všechno funguje –
  Fluent po 1. přepnutí do času nastaví SIMPLE (při dalším přepnutí už Coupled nechá), Coupled se znovu nastaví,
  explicitní relaxace jde (ustálený a nestacionární režim mají ve Fluentu vlastní hodnoty, ustálený po dopočtu zůstane
  0,5 / 0,5), obnova ze `steady_*.dat.h5` je bitově přesná (průtok i Q), prodloužení okna funguje. Pokles reziduí v
  kroku: Coupled 10 it. / relaxace 0,75 kontinuita 2,4×, rychlosti 4,5×, energie 7,6×; opatrně (15 it., 0,5, τ/40)
  3,4× / 11× / 24×; dřívější SIMPLE 6 it. 1,2× / 2× / 9×. Čas: ustáleně 1,84 s/it., v čase 1,30–1,39 s/it. (0,64 mil.
  buněk, 12 jader) → standardní síť ~11,5 / ~8 s/it. **Druhý test** (stejný návrh, jiná síť 637 566 buněk): časový
  průměr Q 15,07 W proti 15,04 W (0,16 %), průtok 0,2 % – průměr v čase je dobře opakovatelný, ustálené Q po 300 it.
  se lišilo o 2 % (14,99 / 15,30 W). **Třetí test** (síť 640 736 buněk, 6 vnitřních zón): časový průměr Q 14,92 W –
  ze tří sítí téhož návrhu 15,04 / 15,07 / 14,92 W (rozpětí 1 %), průtok 0,2 %; ustálené Q v kontrolních bodech
  kolísá ±2,5 % (14,8–15,5 W), proto se průměruje v čase. Rozdíly návrhů pod ~1 % (hrubá síť, krátké okno) brát
  jako šum. Bilance energie v průměru +3,4 % (vzduch odnáší teplo se zpožděním ~τ, okno testu 1,5 τ je krátké;
  ustáleně ≤ 1 %) – report testu ji vypisuje. **Čtvrtý test** (síť 641 478 buněk, bez stair-step, min. ortogonální
  kvalita 0,041): Q 15,10 W (ze čtyř sítí 14,92–15,10 W), bilance +0,9 %; sonda potvrdila, že hned po přepnutí do
  času je spřažení SIMPLE a `p_v_controls` neaktivní („the object is not active“), dokud se znovu nenastaví Coupled.
  **Pátý test** (20. 12. 2026, n02, 39 min, síť 641 586 buněk, min. ortogonální kvalita 0,050) – první s pojistkami
  (`_attr`, `safe_transient` / `safe_restore`, průběžný zápis ustáleného výsledku): umělá divergence → přesná obnova →
  opatrné opakování doběhlo (Coupled, 15 it., relaxace 0,5), v summary.json nezůstal `transient_running`, v logu
  žádná chyba skriptu. Q v čase 14,80 W (z pěti sítí 14,80–15,10 W, rozpětí 2 %), bilance +1,5 %.
- Licence ANSYS: bere ji Fluent **jen z nastavení clusteru** (instalace ANSYS na Chronosu; v prostředí skriptu proměnná
  s licencí není). Aplikace licenci nezadává ani neposílá – pole Licence ANSYS bylo 20. 12. 2026 odstraněno a uložená
  hodnota se z nastavení počítače smaže (`ANSYSLMD_LICENSE_FILE` poslaný v příkazu na Chronosu do skriptu stejně
  nedorazil, všechny dávky běžely s nastavením clusteru). `run_item.sh` jen předá Fluentu případnou proměnnou z profilu
  clusteru; report testu kontroluje, že se Fluent připojil k licenčnímu serveru (adresu nevypisuje).
- **Export objemu (oprava 20. 12. 2026):** dřív se exportovaly vnitřní zóny sítě jako plochy. Settings API `interior--fluid`
  odmítne a TUI ho přeskočí; bez dalších vnitřních zón zůstal prázdný seznam = celý objem (náhodou správně), ale
  s mezní vrstvou FTM někdy vytvoří další vnitřní zóny (`hotend.1:21073`, `interior-19777.1` …) a export zapsal jen
  ty (2. test: 889 uzlů místo 282 882; v dávce 19. 12. tak dopadly import_kratka_back_kapota, …_kapota_2 a
  o2_platforma – objem na clusteru je neúplný). Teď prázdný seznam ploch (celý objem) a `cases[].volume_nodes`;
  `cfd_results.volume_incomplete` (málo uzlů nebo vstup / výstup mimo obálku bodů) zablokuje proudnice a řezy z objemu,
  report testu to hlásí jako CHYBA. Ověřeno 3. testem: síť měla 6 vnitřních zón (`hotend.1:21549`,
  `interior-20329.1–4`) a objem má 284 317 uzlů.
- Spuštění workeru (`cfd_batch.start_batch`): do 20. 12. 2026 `cd … && nohup … &` – bash poslal na pozadí celý
  řetěz i s výstupem ssh, příkaz visel do konce workeru a po 40 s na uzel hlásil „Příkaz na clusteru trval příliš
  dlouho“, ačkoli worker běžel (dávky mají v batch.json prázdné `nodes`). Teď `cd … || exit 1; … nohup … & echo
  SPUSTENO $!` (vrátí se hned); když odpověď nepřijde, `worker_running` ověří workers/<uzel>.json a `kill -0`.
  Ověřeno 3. testem (worker začal ve stejné sekundě, kdy se příkaz vrátil).
- Fluent 2025 R1: `surface_integrals.get_*` přes víc zón vrací navíc i součet / průměr (další klíč) – `solve.py` bere jen požadované zóny (`_only`, výsledky mají `thermal.sum_fixed`). Dávky bez `sum_fixed` (do 15. 12. 2026) mají `q_hot` a `area_hot_m2` dvojnásobné; aplikace je opraví podle součtu `q_zones` (`cfd_results.thermal_metrics`, poměr ~2).
- **Síť v řezech (od 20. 12. 2026):** `solve.py` po založení řezů (`export_slice_mesh`) vezme z field data PyFluentu
  (`session.fields.field_data`; zkouší `get_field_data`, `get_surface_data` nové i starší podoby a `new_transaction`)
  vrcholy a propojení řezů, nechá mnohoúhelníky (průřezy buněk) do 30 mm od středu heatboxu v jeho osách a zapíše
  `results/slicemesh_<osa>.npz` (points [m], counts, conn) a `summary.json` → `slice_mesh` (soubory, počty, použité
  API, chyby). Chyba výpočet nezastaví (jen log a `slice_mesh.errors`); testovací dávka pak uloží ukázku Tecplot
  exportu. Výsledky kreslí síť jednou cestou ze společných hran (`cfd_results.mesh_path`, `add_artist` – `add_patch`
  počítal meze os přes každý segment, 5 s), řezy dopočtené z objemu síť nemají. **Ověřeno 4. testem (20. 12. 2026):**
  `get_surface_data`, 13–18 tis. buněk na řez za 1,3 s; uzly sítě leží v bodech řezu z CSV (shoda ~1e-6 mm), uzly na
  hranicích paralelních oddílů se opakují. Pole se proto kreslí přímo na buňkách sítě (`mesh_triangles` vějířem,
  `mesh_values` spáruje uzly s body řezu do 1e-3 mm) – černé jsou jen díly a stěny; bez sítě trojúhelníkování bodů
  s maskou dlouhých hran (`_gap_triangles`, 2,5 mm), která na hrubé síti zakryla tekutinu v hexcore buňkách ~3 mm
  (se sítí mez 1,2 × p99 nejdelší hrany buňky – jen pro šipky). Kreslení 3 řezů ~1 s. Standardní síť (dávka
  20. 12. 2026, ~25–35 tis. buněk na řez) má v síti řezu desítky zdvojených mnohoúhelníků a nulových ploch – tricontourf
  se na hraně sdílené ve stejném směru zacyklil a okno CFD při otevření zamrzlo; `_valid_tris` takové trojúhelníky
  vypustí. Řezy se kreslí, až když je jejich tab vidět (okno se otevře za ~2 s, řezy standardní sítě ~4 s).
  Návrh stažený během výpočtu (state.json `meshing` / `solving` / `packing`) s průběžným zápisem má stav `running`
  („dopočet běží“), ne `crashed`.
- Výsledky (`summary.json` → `cases[].thermal`): `q_hot` [W] = výkon topení (to měří pravidla), `q_air`
  (bilance), plocha hotendu; v aplikaci G = Q/ΔT, h̄, ε = Q/(ṁ·cp·ΔT), T výstupu, odhad odporu vnitřního proudění
  D = ṁ·v∞ − Σ(ṁ·u + p·A) a Q/D. Export `hotend_<případ>.csv` (heat-flux, y-plus), teplota v řezech i objemu.
- Přepočet starých výsledků (`cfd_rerun`): starý i nový heatbox mají stejnou vnější krychli 50 mm a otvory Ø16 uprostřed stěn a kanály v STL končí v rovině vnější stěny, takže nový heatbox navazuje stejně jako starý (ověřeno na všech 27 stažených návrzích). Výstupy dostanou okrajové podmínky z původního `case.json`, ostatní (vzduch, blok, šroub, Cp0, dopočet) z Nastavení. Starší dávky bez `hb_frame` s otočeným heatboxem: osy ze stěn skořepiny, z 24 souměrných natočení krychle to nejbližší bez otočení (orientace vnitřku je odhad).
- Varianty stejné soustavy s jinou podmínkou výstupu (slug `_2`, např. K3 Cp −0,2) mají stejný popisek; Výsledky k němu
  připíší výstupy s jinou podmínkou než Cp 0 (`cfd_results.bc_suffix`). Spadlý návrh má po stažení jen logy a
  summary.json bez případů (v seznamu „chyba (staženy logy)“).
- Výsledky dávek jsou samostatné ve složce `cfd_batches/<id>/` (case.json, geometry/system.stl, results/) a nezávisí
  na platformě. Od 13. 12. 2026 se do `case.json` zapisuje `"heatbox": {"model": "hotend"|"dutina"}` a `"thermal"`;
  starší dávky je nemají = **starší výpočet průtoku se starým heatboxem s prázdnou dutinou** – zůstávají jen pro
  prohlížení (průtokové sloupce), nové dávky jsou vždy tepelné. Oba druhy nejsou přímo srovnatelné.

## CFD celého auta v tunelu (od 23. 12. 2026, sítě a výpočet upravené 26. 12. 2026 podle Convergence study)
- Celé auto v měřicí části tunelu LÚ (700 × 500 × 2000 mm) i s kanály, heatboxem a hotendem (60 °C). Z jednoho výpočtu
  vyjde odpor, vztlak na obou nápravách a chladicí výkon při 25, 35 a 45 m/s. Kola se netočí, snímače ani stojan se
  nemodelují. **Rozhodnutí uživatele:** auta se berou vždy z otevřeného projektu (konec každé větve a aktuální krok
  každého modelu, i bez kanálů), dřív simulované soustavy (O1, O2 …) se nepřenášejí; přesnost se ověřuje na vlastním
  autě: sítě ověřila Convergence study s C1, druhý model turbulence zbývá.
- **Vstupy** (`car_cfd.default_setup`, v projektu jako `car_cfd`): mezera kolo–podlaha 12 mm (na fotkách z loňského finále
  10,5–14 mm), střed auta 850 mm od začátku měřicí části, vzduch 25 °C a 983 hPa = 1,149 kg/m³ (displej tunelu
  z loňského finále), turbulence na vstupu 0,5 % (odhad). Auto zakrývá asi 6,3 % průřezu; stěny tunelu se počítají
  skutečné, bez korekce.
- **Oblast** (`tunnel_box`): měřicí část x −850 až +1150 mm, před ní 400 mm s klouzavými stěnami (`tun_slip`: v síti stěna,
  v solveru souměrnost), za ní 1000 mm k výstupu; y ±350, podlaha z = −18,5 − mezera, strop o 500 výš. Vstup rychlost,
  výstup tlak, podlaha a stěny pevné.
- **Geometrie** (`build_geometry`, 30–90 s, hlavně přesný řez kanálů): uzavřená karoserie s kanály (`cut.closed_parts`), stěny kanálů oříznuté
  krychlí heatboxu, heatbox a jeho vnitřek z `cfd_heatbox`; z podvozku, kol, interiéru a podstavce heatboxu jen to, co
  z karoserie vyčnívá. Kanály jsou otevřené do okolí, takže odpadají odhady Cp0 a Cp výstupů. Zóny: `tun_*`, `car_body`,
  `car_payload` (vyčnívající interiér), `car_plate`, `car_holder`, `car_wheels_f` / `_r`, `wall_<kanál>`, `heatbox`,
  `hotend`, `hb_*`. Karoserie, kterou nejde uzavřít, nebo kanál mimo otvor heatboxu = chyba a auto se neodešle; porušená
  pravidla soutěže jen varují.
- **Síť** (`MESH_PRESETS`): Fault-tolerant Meshing, poly-hexcore, mezní vrstva last-ratio, vždy odstupňovaná
  (stair-step). **Rozhodnutí uživatele:** sítě nezhrubovat, jde i o přesnost; jedno auto může počítat na víc uzlech;
  nastavení a zjemnění musí být dobré pro každé možné auto. Pět sítí se liší měřítkem (`MESH_RATIO` 1,27 mezi
  sousedními), jen kanály, heatbox, hotend a první vrstva (`SAME`) se od jemné sítě dál nezmenšují (chlazení je na ní
  hotové a menší buňky v kanálech shodily výpočet). Stejné sítě používají dávky, Test simulací (hrubou) i Convergence
  study. Odhady pro běžné auto (C1), tři rychlosti a 12 jader na uzel (kratší čas = každá rychlost se ustálí hned):

  | Síť | Buněk | Karoserie [mm] | Kanály [mm] | První vrstva, počet | Čas | Paměť uzlu |
  |---|---|---|---|---|---|---|
  | hrubá (rychlá zkouška) | 2,0 mil. | 1,24–6,1 | 0,60–3,1 | 0,028 mm, 10 | 3–7 h | 20 GB |
  | standardní (rychlé srovnání) | 3,6 mil. | 0,98–4,8 | 0,58–2,5 | 0,022 mm, 13 | 6–11 h, na 4 uzlech 2–4 h | 27 GB |
  | **jemná (výchozí, porovnání aut)** | 6,4 mil. | 0,77–3,8 | 0,46–1,95 | 0,017 mm, 16 | 10–20 h, na 4 uzlech 4–7 h, na 12 2–3 h | 40 GB |
  | velmi jemná (ověření nejlepších) | 10,5 mil. | 0,61–3,0 | jako jemná | 0,017 mm, 18 | na 2 uzlech 11–20 h, na 4 6–11 h, na 12 3–5 h | 38 GB na 2 uzlech |
  | extra jemná | 17,7 mil. | 0,48–2,4 | jako jemná | 0,017 mm, 20 | na 3 uzlech 13–24 h, na 4 10–19 h, na 12 5–8 h | 41 GB na 3 uzlech |

  Auto s vířiči, štěrbinami a těsnými podběhy je skoro dvakrát větší (`test_exp`: 3,7 / 6,7 / 12,4 / 21,3 mil. buněk;
  podle testu ve skutečnosti o 5 % víc, 3,9 / 7,0 / 13,0 / 22,3).
  Čas a paměť jsou změřené (testy a studie): iterace trvá 5,8 s na milion buněk a k tomu vyhodnocení
  sil a tepla, 0,35 s + 0,15 s za každý uzel (`SEC_PER_MCELL`, `EVAL_S`), paměť uzlu = 5 GB uzel sám + 5,5 GB spuštěný Fluent bez sítě + 1,5 GB na milion buněk +
  0,76 GB na milion ploch (`SYSTEM_GB`, `FLUENT_GB`, `GB_PER_MCELL`, `GB_PER_MFACE`; na buňku 4 plochy), první uzel
  skupiny má až o 4 GB víc (`GROUP_GB`). Síť vzniká na jednom uzlu a potřebuje tam 6,4 GB + 1,23 GB na milion buněk
  (`MESHER`): víc než 31 mil. buněk nejde, ať je uzlů kolik chce, a aplikace takové auto neodešle (`too_big`). Mezní
  vrstva je u největších buněk karoserie asi 5 mm na všech sítích (poslední vrstva = 35 % buňky), v kanálech a u hran
  tenčí.
- **Místa s poloviční buňkou** (`car_cfd.ZOOM`, boxy z `refinement`), vybraná podle toho, kde se ve studii mezi sítěmi
  měnily síly: každé kolo s podběhem, úplav 100 mm za ním nízko nad podlahou, záď (posledních 30 % délky auta po třech
  stupních podle obrysu a 20 % za ní) a příď s hranou kapoty (14 %). Úplav za autem má buňky jako okolí auta do 0,6
  délky auta (`WAKE`).
- **Ústí kanálů** (`exp_cfd.mouths`, od 28. 12. 2026 u každého auta): buňky podle užšího rozměru otvoru (`MOUTH_CELLS`
  6 napříč), po polovinách buňky v okolí auta, nejvýš osmina. Sací hrdlo má jemně i obrubu (3 buňky na tloušťku stěny),
  okolí krku (8 buněk na výšku) a úplav za ním (8 výšek); u výfuku se sleduje proud ven a po proudu. Výfuk do 35 mm před
  podběhem fouká na kolo a bere se jako vzduchová clona. Běžnému autu to přidá asi 0,2 mil. buněk.
- **Otisk sítí** (`car_batch.recipe`): každá dávka si pamatuje, s jakými velikostmi sítí vznikla. Když se změní, chce
  box s testy nový Test simulací a Srovnání varuje, že auta nejsou na stejné síti (`car_eval.mixed`; stejně i u jiného
  modelu turbulence nebo polohy auta). Auta srovnávat jen na stejné síti: chyba sítě je u nich podobná a z velké části
  se odečte.
- **Síť podle auta** (ověřeno na geometrii všech 14 aut z projektů a ve Fluentu na C4, třetí test): pevné velikosti by
  úzkým místům nestačily.
  - *Úzké kanály:* `duct_shapes` změří šířku kanálu; pod `NARROW` 9,9 mm se buňky zmenší úměrně šířce (`duct_size`), na
    standardní síti jsou napříč aspoň 4 a mezní vrstvy k tomu (C4 na hrubé síti: 23–28 buněk i s vrstvami). Týká se C4,
    Modelu G a K1 v `test_exp` (štěrbiny 2–8 mm), C1–C3 mají 14–16 mm.
  - *Kola:* při mezeře pod `TIGHT` 4,8 mm (Mezera u kola + Rozšíření oblouku) má kolo těsně kolem sebe ještě box se
    čtvrtinovou buňkou (`tight_wheels`). Týká se to každého nového modelu (výchozí mezera 2 mm): s kanály C1 má na jemné
    síti podle odhadu 8,4 mil. buněk místo 6,4 a potřebuje dva uzly (9–16 h), na velmi jemné 14,2 mil. a tři uzly.
    S clonou a řadou vířičů 120 mm je to 11,5 mil. (dva uzly, 12–22 h) a 19,4 mil. (tři uzly, 14–26 h). Na mezeru 2 mm
    vychází na hrubé síti 1,3 a na jemné 2,1 buňky; ve Fluentu ještě neběžela, mezeru 5 mm rozlišily testy i při 0,8.
  - *Štěrbina mezi kolem a vnitřní stěnou podběhu* (podle pravidel aspoň 2 mm): do `SLIT` 3 mm ji vyplní už geometrie
    (`_slit_fill`), jinak ji obal na každé síti zacelí jinak a sítě by se nedaly porovnat.
  - *Odhad buněk* (`mesh_cells`): po kontrole geometrie se z ploch, hran, kanálů a kol spočítá síť konkrétního auta
    a podle ní čas, paměť a uzly. Proti šesti hotovým sítím (C1 na čtyřech, Model A a C4) vychází o −8 až +6 %. Rozsah
    přes 13 aut: standardní 2,7–3,9 mil., jemná 4,9–7,1, velmi jemná 8,8–12,5, extra 16–23 mil. Jemnou síť unese
    u každého z nich jeden uzel (nejvýš 43 GB), velmi jemnou dva, extra jemnou tři (Porsche 911 čtyři). Čtrnácté je
    `test_exp`, skoro dvakrát větší.
- **Výplň objemu** (`set_fill` v `car_mesh.py`): úloha Update Region Settings mění výplň jen u oblastí v seznamech `Region…`
  (nové hodnoty) a `OldRegion…` (původní); samotnou tabulku `AllRegion…` Fluent přijme, ale neudělá nic. Skript proto
  výplň po nastavení přečte zpátky (`GlobalSettings.FTMRegionData`) a když nesedí, zkusí to znovu (nejvýš třikrát, potom
  ještě v úloze Generate the Volume Mesh). Výsledek je v `mesh_info.json` (`fill_want`, `fill`). Druhý test potvrdil,
  že to funguje (79 % mnohostěnů, 21 % krychlí, síť napoprvé). Stejnou chybu má `mesh.py`: všechny sítě chlazení jsou
  hexcore se čtyřstěny. Kvůli srovnatelnosti dávek se to tam nemění.
- **Kvalita a opakování sítě:** pár nejhorších buněk stačí, aby výpočet divergoval. Síťovač proto vylepšuje buňky už od
  ortogonální kvality 0,1 (`QUALITY`, argument `OrthogonalQuality` úlohy Generate the Volume Mesh; Fluent má sám 0,04)
  a na zbylé použije řešič Poor Mesh Numerics. Stupeň 0 poly-hexcore, 1 totéž s výchozí mezí 0,04, 2 hexcore s méně
  vrstvami, 3 navíc s tenčí mezní vrstvou. Po nepovedené objemové síti skript vypíše `>> OPAKOVAT` a `run_item.sh`
  spustí síťovač znovu od začátku o stupeň výš (`mesh_relax.txt`, nejvýš 4 pokusy); stejně po zaseknutí, časovém limitu
  a pádu Fluentu. Průběh paměti zapisuje do `pamet.log`.
- **Výpočet přes víc uzlů** (jen auta; dávky chlazení berou vždy jeden uzel): síť vznikne na jednom uzlu, výpočet může běžet
  na dvou až dvanácti najednou (`MAX_GROUP`, do 28. 12. 2026 nejvýš na čtyřech). **Rozhodnutí uživatele:** co se nevejde do paměti jednoho uzlu, má běžet
  paralelně (jde i o přesnost, ne jen o rychlost); když je uzlů víc než aut, rozdělí se mezi auta všechny; uzly, které čekají
  na síť, zůstanou zabrané; místo obsazeného uzlu se vezme jakýkoli jiný volný kromě prvního (n01) a uzlů pro FEM.
  - Kolik uzlů auto potřebuje, určí předem odhad (`estimate`, nejvýš `SAFE_GB` 44 GB na uzel) a na clusteru znovu skutečný
    počet buněk a ploch sítě (`pick_nodes` v `run_item.sh`). Když síť vyjde větší a do paměti se nevejde, vezme si skript
    další volné uzly ze `spare.txt` (`grow_nodes`, nejvýš 8 celkem); bez nich skončí a napíše, kolik uzlů potřebuje.
    Transition SST potřebuje na jemnou a velmi jemnou síť dva uzly, na extra jemnou čtyři.
  - **Rychlosti zároveň** (`SPLIT_FROM` 4, `run_parts` v `run_item.sh`): 35 m/s počítají všechny uzly společně, potom se
    skupina rozdělí na poloviny a 45 a 25 m/s běží najednou, obě z řešení 35 m/s (složky `cast_1`, `cast_2`; výsledky
    složí `merge_parts`). Dvě menší skupiny ztratí na spojení míň než jedna velká. Všechny tři najednou by se nevyplatily:
    z hotového řešení stačí dalším rychlostem polovina iterací. Část, která spadne, se spočítá znovu na celé skupině
    (`cast_3`); když se polovina nespustí nebo nemá dost paměti, běží rychlosti po sobě.
  - **Rozdělení** (`plan`): při aspoň tolika autech jako uzlech počítá každý uzel jedno auto a skupiny mají jen výpočty,
    které jeden uzel neunese (počítat auta jedno po druhém na všech uzlech je pomalejší: zrychlení je menší než počet uzlů
    a síť dělá vždy jen jeden). Když je uzlů víc než aut, rozdělí se mezi auta všechny (`own_groups`); další uzel dostane
    auto jen, když ho zrychlí aspoň o 2 % (`MORE_NODES`). n04 má jen 39 GB: síť pro velké auto nevytvoří a skupinu proto
    nevede, počítat v ní ale může (`fits`, `node_gb`, `weak_nodes`). Když výpočet přes víc uzlů v posledním testu
    nefungoval, dostanou skupinu jen auta, která ji musí mít.
  - **Vyplatí se 12 uzlů?** Pro jedno velké auto ano: `test_exp` na jemné síti (13 mil. buněk) 9–17 h na 3 uzlech, 8–14 h
    na 4, 5–8 h na 8, 4,5–7 h na 10 a 4–6,5 h na 12. Stojí to ale 1,5–2× víc práce uzlů, proto je víc aut lepší počítat vedle sebe (dvě na 12 uzlech
    [6, 6] 6–10 h, tři [4, 4, 4] 7–13 h) než jedno po druhém.
  - Skupinu spustí `worker.sh <id> <jader> n03,n04 <značka>` na každém uzlu; první ji vede, ostatní čekají na síť a po velkých
    výpočtech berou auta samy. S `GROUP_ALL=1` bere skupina i auta, která by se vešla na jeden uzel.
  - **Držení uzlů** (`HOLD=1`, `hold` ve `worker.sh`; jen auta, jejich testy a studie): Chronos nemá plánovač a uzel, na kterém
    nic neběží, ukazuje ostatním jako volný. Worker se proto na svůj uzel přihlásí terminálem a `chronos status` pak hlásí
    „is connected“; přihlášení skončí s workerem. Druhý test potvrdil, že to tak Chronos opravdu hlásí (čekající n22 byl
    obsazený; `batch["test"]["held"]`, řádek v reportu). Aplikace bere čekající uzly jako obsazené vždycky (`cfd_batch.node_status`).
  - **Náhrada obsazeného uzlu** (`cfd_batch.replace_busy`, stejná i pro dávky chlazení): při načtení stavu uzlů se místo
    zaškrtnutého uzlu, který má někdo jiný nebo neběží, zaškrtne nejmíň zatížený volný (`swap_checked`; uzly s vlastním
    výpočtem zůstanou) a znovu se to ověří těsně před spuštěním (`free_nodes`). Když se uzel skupiny obsadí až během
    síťování, vezme `run_item.sh` jiný ze seznamu `spare.txt`, který s dávkou nahrála aplikace (`take_spare`: nikdo přihlášený,
    zátěž pod 1, dost paměti); bez náhrady čeká 10 minut a dál počítá na uzlech, které má, když se na ně vejde, jinak až 2 h.
  - Uzly spojuje TCP: `3ddp -t<všech jader> -cnf=fluent.hosts -ssh -peth` (ověřeno dvěma testy na n21 + n22, spojily se
    napoprvé); ve starším výpočtu bez `-peth` Fluent hned spadl. n21 a n22 mají i rychlou kartu (40 Gb/s) a data jdou
    přes ni (třetí test: 4,2 GB proti 0,05 GB obyčejnou sítí; řádky `zkouska odeslano` v env.txt). Když se uzly nespojí,
    `run_item.sh` zkusí ještě dva způsoby (`MPI_WAYS`, logy `log.spojeni1–3`) a potom jeden uzel, pokud se na něj výpočet
    vejde. Licence se berou po jádrech: když chybí, výpočet počká 5 minut, potom ubírá uzly (`fewer_nodes`) a teprve na
    nejmenším možném počtu čeká až 2 h.
  - Zrychlení: změřeno na 2, 4, 5 a 10 uzlech (test `20261228_214110`: hrubá síť 3,9 mil. buněk, 10 uzlů 7,6 s na iteraci,
    5 uzlů 8,2 s, licence stačily na 120 jader). Samotné počítání se s uzly zrychluje dobře, spojení stojí 22 % a 2 % za
    každý uzel nad dva (`LINK`, `_solver_s`). Víc než polovinu času na 10 uzlech ale vzalo vyhodnocení sil a tepla po
    dílech: Fluent na každý dotaz čeká na všechny uzly a jedna kontrola jich měla 45.
  - **Vyhodnocení po iteracích** (`car_forces`, `hot_heat` v `car_solve.py`, od 28. 12. 2026): síly po dílech se čtou jen
    při každé třetí kontrole (`PARTS_EVERY`), mezi nimi tři reporty za celé auto; teplo jedním dotazem. Celkové síly
    a teplo vyšly na napodobenině stejně na bit, rozpad po dílech má jen míň vzorků. První kontrola ověří, že obě cesty dají totéž
    (1e-3), jinak se počítá postaru a je to v logu. Podle odhadu 5,0 místo 7,6 s na iteraci na 10 uzlech hrubé sítě;
    ve Fluentu ještě neběželo, skutečnost ukáže `cases[].eval_s_per_iter` a řádek v reportu testu. Jemná síť pak počítá
    na 2 / 4 / 8 / 12 uzlech 1,6 / 3,0 / 4,8 / 5,8× rychleji než na jednom, `test_exp` 1,6 / 3,1 / 5,4 / 6,9×.
  - Síťové karty: rychlou (40 Gb/s) mají jistě n21, n22 a n24–n27, u ostatních se to neví. Aplikace je před spuštěním
    přečte (`FAST_CARD`), do skupin dá napřed uzly s rychlou kartou a do záznamu práce napíše, které mají pomalou; na
    dvanácti uzlech s 1 Gb/s by výpočet trval asi o čtvrtinu déle (odhad).
- **Výpočet** (`car_solve.py`): k-ω SST (volitelně Transition SST) + energie, Coupled, ustáleně. Nejdřív 35 m/s, potom
  45 a 25 m/s, obě z uloženého řešení 35 m/s (od čtyř uzlů zároveň). Ustálené řešení kmitá (úplavy), výsledek je proto průměr po iteracích
  (`ITER`): rozjezd se vynechá (250 iterací, u dalších rychlostí 80), průměruje se všechno po něm a počítá se, dokud
  nejistota průměru (dvě směrodatné chyby z pěti úseků, `settled`) neklesne pod 1 % u odporu, 1,5 % odporu u vztlaků
  a 2 % u tepla; 450–900 iterací, další rychlosti 230–450. `summary.json` se zapisuje po každé rychlosti (`cases[].sem`,
  `avg_from`, `level`, `tries`), síly po dílech do `forces.csv` po 5–11 iteracích. Aplikace ukazuje odpor s nejistotou
  (±).
  - **Divergence** (`LEVELS`): pozná se hned z první nesmyslné síly nebo tepla (`is_bad`) a rychlost se zkusí znovu
    o stupeň opatrněji, nejvýš dvakrát: vylepšení sítě, Poor Mesh Numerics na víc buněk (kvalita pod 0,1 → 0,2 → 0,3),
    pseudo-časový krok 1 → 0,5 → 0,3 a rozjezd 150–250 iterací 1. řádem. Když přišla až po rozjezdu, pokračuje se
    z řešení uloženého po něm. Další rychlosti začnou na stupni, na kterém doběhla první.
- **Model turbulence (rozhodnuto 26. 12. 2026):** pro všechna auta ustálený RANS k-ω SST. Úplav za autem (dva podélné
  víry ze zádi a malá bublina) má na všech sítích stejný tvar a jde o pořadí aut, ne o absolutní čísla. Odhady na jemné
  síti pro jednu rychlost: URANS 27–107 h (krok 0,1–0,2 ms, 3–12 tisíc iterací), DES / SBES 150–300 h, LES s rozlišenou
  mezní vrstvou neproveditelné; DES navíc odpor aut spíš nadhodnocuje (až o 10 %). URANS má smysl nejvýš jako kontrola
  dvou tří nejlepších aut, v aplikaci není.
  Od 28. 12. 2026 má SST zapnutou opravu na zakřivení proudnic (`CURVATURE`): bez ní podélné víry od vířičů, kol a hran
  zádě zanikají moc rychle. Report testu ji ověří, Srovnání varuje, když ji některé auto nemá.
- **Testy** (box nad Chronosem v Nové simulaci, vždy pro vybrané auto; samostatné tlačítko Testovací dávka už není):
  - **Test simulací** (`car_test`): hrubá síť a zkrácený výpočet všech tří rychlostí, na jednom uzlu 1,7 h (C1) až 2,9 h
    (`test_exp`), na deseti až dvanácti 35–55 min. Report porovná každou položku nastavení s hodnotou přečtenou z Fluentu (tabulka
    Zadáno × Ve Fluentu: vyhovuje / nesedí / nejde ověřit), zkontroluje síť i její nejhorší buňky, síly, teplo, exporty,
    paměť a čas a napíše, jestli se může spustit dávka a Convergence study a jak dlouho potrvá jemná a velmi jemná síť
    tohoto auta na 2, 4 a 12 uzlech. Čísla auta z něj nejsou výsledek (výpočet se neustálí). Na konci zkusí na 30 iterací
    i opatrné opakování (`careful`), ať je jisté, že po divergenci bude fungovat.
    Zaškrtnuté uzly (nejvýš 12) počítají společně přesně jako v dávce, od dvou i se dvěma rychlostmi zároveň
    (`TEST_SPLIT`). Výsledek je v `report.json` → `pair` = {ok, text, nodes (na kolika uzlech běžel)}: když to nefunguje,
    dotazy před odesláním na to upozorní a studie vezme jen sítě pro jeden uzel. Dřívější zkouška ve složce `uzly/` už není.
  - **Convergence study** (`car_study`): stejné auto na třech nebo čtyřech sítích, jen 35 m/s, nejistota průměru do
    0,6 % a aspoň 600 iterací. Sítě jsou nejjemnější, jaké zaškrtnuté uzly unesou (`study_jobs`): C1 na jednom uzlu
    hrubá, standardní a jemná (13–21 h), na dvou standardní, jemná a velmi jemná (14–23 h), od tří navíc extra jemná (tři
    uzly 19–30 h, čtyři 14–22 h, osm 7–11 h, dvanáct 5–8 h). `test_exp` extra jemnou nevytvoří a potřebuje aspoň dva
    uzly (dva 16–25 h, dvanáct 6–10 h). Pro odpor, oba vztlaky a chladicí výkon dá řád konvergence a odhad
    bez chyby sítě (ze tří nejjemnějších), nejistotu (GCI) a napíše, která síť stačí (`TOL`: odpor 2 %, vztlaky 3 %
    odporu, teplo 3 %) a kde se síly mezi sítěmi mění nejvíc. Když se rozdíly se zjemněním nezmenšují, neextrapoluje.
  - Box ukazuje jen poslední test a poslední studii; když se po testu studie nemá spustit, napíše proč (stejně i dotaz před
    odesláním studie). Stav běžících se čte každých 60 s. Stažení rovnou spustí vyhodnocení
    (`report.txt`, `report.json`), oko otevře stránku Dávka. Stav a logy se berou ze složky výpočtu, ne z `results/` (tam
    mohou být z minulého pokusu); report z minulého běhu je tak označený (`car_test.outdated`).
- **Únik do karoserie** (díra v obalu) hlídají dvě kontroly: plocha auta po obalení proti geometrii (`car_mesh.py`, poměr
  > 1,5 = konec; na Chronosu Fluent plochy zón nevrací, takže tam neplatí) a objem tekutiny proti geometrii (`car_solve.py`,
  o víc než 30 % objemu auta = konec).
- **Vyhodnocení** (`car_eval`): síly po zónách fx, fz a moment kolem osy y v bodě (0, 0, 0): my = z·Fx − x·Fz. Snímače
  x = ±130 mm, z = 0 (a = 130 mm): L_přední = L/2 + M/(2a), L_zadní = L/2 − M/(2a). Q = hotend + šroub jako žebro (stejně
  jako CFD chlazení). Body **D + P** (odpor + chlazení, nejvýš 100) jsou proti nejlepšímu vlastnímu autu a jen když jsou
  známé obě složky. Report testu porovná síly z Fluentu s integrálem tlaku a tření přes povrch auta
  (`body_surface_force`; bez ploch schovaných v podvozku) – odhalí špatné znaménko nebo bod momentu.
- **Stabilita** podle pravidel (`lift_ratio`, `stability`, `points`): poměr 100 · L_přední / L_zadní při 25, 35 a 45 m/s,
  výsledek je jeho rozptyl, body = 50 · N_min / N proti nejlepšímu vlastnímu autu; potřebuje všechny tři rychlosti. Ukazuje
  se zvlášť a do D + P se nepočítá: rozptyl je velmi citlivý, když je vztlak některé nápravy blízko nuly, a o pořadí by
  rozhodovala nejistota CFD.
- **Krok CFD** (lišta mezi Experimenty a Finální analýzou, rozložení podle náčrtků uživatele) má dole pod 3D oknem dvě
  záložky. **Rozhodnutí uživatele:** výsledky aut nemají vlastní okno, všechno je ve 3D okně nebo místo něj.
  - **Nová simulace:** vlevo Modely pro CFD, pod nimi box s testy a Chronos, uprostřed jen 3D s tunelem (přepínač Auto /
    Tunel), vpravo Nastavení výpočtu s tlačítkem Odeslat. Klik na auto ho jen zobrazí, historie ani rozpracované změny se
    nemění.
  - **Vyhodnocení výsledků:** vlevo dávky a jejich auta (zaškrtnutá jsou ve srovnání, klik auto zobrazí), stažení,
    Spustit / dopočítat, Zastavit, smazání a Chronos. Ve 3D je auto z výsledků: tlak Cp, smykové napětí nebo y+ na
    povrchu, řezy a proudnice; vpravo čísla auta a volby zobrazení. Nahoře se místo 3D přepne Srovnání (tabulka, body,
    grafy), Průběh, Řezy (na buňkách sítě), Kanály nebo Dávka.
  - **Řezy ve 3D:** Podélný, Vodorovný a Příčný, i všechny najednou, s veličinou, se sítí výpočtu nebo „Jen síť“ (čáry, auto
    je přes ně vidět). Se sítí řez přeskakuje mezi uloženými rovinami, bez ní jde posunout kamkoli. **Proudnice** kolem auta
    nebo kanály; „Kreslit do“ říká, kam až podél auta se nakreslí (0 % = před autem, 100 % = za autem).
  - **Odtržení proudu ve 3D** (Povrch auta → Barva → Odtržení proudu, `car_sep`; zadání uživatele 28. 12. 2026: „nevím
    úplně jak to místo rozpoznat“): zelená = vzduch u povrchu teče dozadu a proud drží, žlutá = skoro stojí (pod 0,1 %
    dynamického tlaku), červená = teče zpátky k předku, proud je odtržený. Bílá čára je místo, kde se odtrhává, šipky
    směr u povrchu. V panelu je vysvětlení a tabulka, kolik mm před koncem auta odtržení začíná na kapotě, střeše a obou
    bocích při každé rychlosti (`where`; největší odtržená plocha, nejmíň 1 cm²). Pro stabilitu je dobré, když se
    s rychlostí neposouvá. Zaškrtávátko Zpětný proud v prostoru ukáže celý objem, kde vzduch teče zpátky.
    - Směr dávají složky smykového napětí (`x-wall-shear` …, `shear_fields` v `car_solve.py`, od 28. 12. 2026). Starší
      výsledky mají jen velikost, směr se u nich bere 2 mm nad povrchem z `flow_<případ>.npz`; bubliny tenčí než 2 mm
      proto nejsou vidět. Bez obojího to nejde a poznámka v panelu to napíše.
    - Nehodnotí se (šedě) zadní stěna, kde je proud odtržený vždycky, vnitřky podběhů, kola a kanály.
  - **Paretova fronta** (přepínač Sloupce / Paretova fronta ve Srovnání, stejně i ve Výsledcích okna CFD chlazení): chladicí
    výkon proti odporu, u chlazení Q proti odhadu D při jedné rychlosti. Na frontě je návrh, který žádný jiný nepředčí v obou
    veličinách zároveň. Auto mimo frontu nemůže mít víc bodů D + P než to, které ho předčí, ať dopadnou ostatní týmy jakkoli;
    pořadí na frontě závisí na nejlepším týmu (čárkovaná čára = stejně bodů jako nejlepší vlastní auto). Stabilita ve frontě
    není. Prázdný bod = neustálený výsledek.
  - Připojení je společné s oknem CFD chlazení (`cfd_send.CONN`, `login`, `logout`); server, jméno a uzly se ukládají jen
    v počítači (`account`, `keep_account`). Kolečko myši nad polem v panelu hodnotu nezmění, dokud se do pole neklikne
    (`widgets.guard_wheel`).
- **Proud pro 3D** (`export_flow`, `FlowGrid` v `car_solve.py`): po každé rychlosti se z výpisu celého objemu (~1 GB, čte se
  po kusech a hned se maže) spočítají mřížky podle `car_batch.flow_grids` – kolem auta, dál od něj a jemnější v kanálech
  a heatboxu (úzké kanály mají vlastní `slit`, nejvýš 1,5 mil. políček) – a uloží se do `results/flow_<případ>.npz` (2 MB na
  hrubé síti, desítky MB na extra jemné). Chyba exportu výpočet nezastaví. Bez tohoto souboru nejdou
  proudnice a řezy mají barvy jen ve výchozí poloze. Ověřeno na skutečném proudění dávky chlazení `20261220_232338`: medián
  odchylky rychlosti v mřížce 2 mm je 0,6–1,8 % v∞ a proudnice neprotínají stěny. Report testu porovná mřížku s řezem ze
  sítě: v prvním testu byla odchylka mimo těsné okolí stěn 0,2 % (medián) a 5 % (95 % míst).
- **Síť pro řezy ve 3D** (`export_cuts` v `car_solve.py`, roviny `car_batch.mesh_cuts`): jednou za auto se uloží síť asi v 60
  rovinách po `CUT_STEP` 20 mm (příčné od 50 mm před autem do 200 mm za něj, podélné a vodorovné přes auto) do
  `results/meshcuts.npz` (první test: 59 rovin, 10,6 MB, 35 s; nejvýš `CUTS_LIMIT` 15 minut). Chyba výpočet nezastaví,
  ukáže ji report testu; bez souboru je síť jen ve výchozích polohách řezů (`slicemesh_<jméno>.npz`).
- **Složky:** lokálně `cfd_auta/<id>/` a testy `cfd_auta_testy/<id>/` (obě mimo git); na clusteru
  `~/SKODA/_auta/<návrh>/<id>/`, řízení dávky `~/SKODA/_auta/_batch/<id>/`, testy `~/SKODA/_test_auta/<id>/`. Geometrie se
  posílá jako `system.stl.gz`. `item.env` nese limity, potřebnou paměť a počet uzlů: uzel s malou pamětí auto nevezme (`small`
  ve `workers/`), na auto pro větší skupinu se musí zaškrtnout víc uzlů (`few`, věta z `car_eval.left_over`). Za zaseknutou se
  bere síť, která při nečinném uzlu nic nepíše 10 min + 5,5 min na milion buněk (`STALL`; objemová síť mlčí asi 3 min na
  milion buněk), a výpočet přes víc uzlů po hodině bez výpisu.
- **Testy simulací** `20261224_105919` a `20261224_234952` (Model A), `20261225_145902` (C4): všech 19 položek nastavení
  sedí, reporty sil souhlasí s integrálem tlaku a tření (1–2 %), teplo s ohřátím vzduchu (4 %) a chlazení s dávkou
  chlazení (Q/ΔT bez účinnosti šroubu 0,44 proti 0,45–0,47 W/K u Modelu A, 0,400 proti 0,418 u C4). Odpor při 35 m/s 4,7
  a 6,7 N; rozdíl dělají hlavně kola (0,92 proti 2,43 N), C4 má přední podběhy nahoře otevřené. Čísla jsou ze zkráceného
  výpočtu na starých hrubých sítích, s dávkami je nesrovnávat. Potíže, které už jsou opravené: výplň hexcore místo
  poly-hexcore, pád plynulých prizmat (proto stair-step). Z desky podvozku (`car_plate`) je vidět jen 595 mm² a síťovač
  ji připojuje ke karoserii (celkové síly to nemění).
- **Test simulací** `20261228_214110` (`test_exp`, v dávce jako Model A; hrubá síť, 10 uzlů, 78 min) – první se sítěmi
  a skripty z 26.–28. 12. 2026: všech 20 položek nastavení sedí a **dávka se může spustit**.
  - Síť 3,92 mil. buněk (odhad 3,74) napoprvé za 20 min, min. ortogonální kvalita 0,100, 69 % mnohostěnů a 31 % krychlí,
    všech 53 boxů zjemnění, vířičům zůstalo 100 % a štěrbině K1 99 % plochy. Paměť: síť 12 GB, výpočet nejvýš 14 GB na uzel.
  - Funguje i to, co ve Fluentu běželo poprvé: mez kvality 0,1, Poor Mesh Numerics, oprava na zakřivení proudnic, deset
    uzlů spojených napoprvé, 45 a 25 m/s zároveň na 5 + 5 uzlech a opatrné opakování. Náhradu a přibrání uzlů ani
    ubírání licencí test nepotřeboval, zůstávají ověřené jen na napodobenině.
  - Opravené chyby: pomalé vyhodnocení sil (oddíl Výpočet přes víc uzlů), falešné varování „jiny model turbulence“ po
    spojení rychlostí (`turbulence` v `run_item.sh`; u staženého testu ho vynechá `car_test.same_turbulence`) a odhad času.
  - Čísla ze zkráceného výpočtu, jen orientačně: odpor 2,76 / 5,41 / 9,09 N při 25 / 35 / 45 m/s (Cx 0,34–0,35), vztlak
    při 35 m/s vpředu −4,2 a vzadu +5,9 N, poměr −72 / −72 / −74 %, chladicí výkon 13,9 / 17,6 / 20,7 W, 10,2 g/s heatboxem.
  - Odtržení: na střeše hned za hrdlem sání K2 (205 mm před koncem auta), na bocích za zadními koly (posledních 60 mm).
- **Convergence study** `20261225_172420` (C1, 35 m/s, sítě z 25. 12. 2026 s 3,0 / 5,4 / 9,9 / 18,1 mil. buněk):
  - Odpor 6,89 → 6,69 → 6,44 N, vztlak přední −0,06 → −0,04 → +0,04 N, zadní 4,50 → 4,35 → 4,73 N, Q 12,9 → 13,4 →
    13,4 W, průtok 5,3 g/s. Extra jemná divergovala po 120 iteracích i při opatrném opakování: začalo to v kanálu K2
    u heatboxu (čtyři buňky s kvalitou pod 0,04), první nesmyslná síla byla už v 80. iteraci a skript ji nehlídal.
  - Chlazení je na jemné síti hotové, odpor ne: klesá o 2,8 a 3,8 %, hlavně tlak na šikmé zádi a zadní stěně a na
    předních kolech; tření je na všech sítích 0,88 N. Skutečný odpor bude nejspíš o 10–20 % menší (jen orientační odhad
    pro 2. a 1. řád: 5,9 a 5,3 N), u všech aut podobně. Proto nové boxy zjemnění a srovnávání jen na stejné síti.
  - Rozjezd trval na všech sítích ~250 iterací, potom řešení kmitá s periodou 20–70 iterací a bez zjevného posunu. Nové
    pravidlo ustálení by na těchto datech skončilo po 450–510 iteracích a od dlouhého průměru se lišilo nejvýš o 0,7 %.
  - Za přední hranou kapoty C1 (x ≈ −233, z ≈ 66 mm) se proud na jemné síti odtrhl a na ostatních držel – je na mezi,
    větší zaoblení hrany (R ≥ 6–8 mm) je jistější.
- **Zjednodušení:** plně turbulentní proudění, bez snímačů, stojanu a otvoru v podlaze, turbulence v tunelu je odhad.
  Pořadí podobných aut je spolehlivější než absolutní čísla a velikost rozdílů.

## Rozpracováno (stav 29. 12. 2026) – odsud navázat
- **Auto uživatele `examples/test_exp.acd`** (nový model, podběhy 2 mm, 10 vířičů, čtyři kanály), rozbor 28. 12. 2026:
  - Kontrolou geometrie neprošlo vinou programu: hrdla sání K2 a jeho zrcadla se překrývala, ústí sahalo kousek pod
    střechu a oba kanály se u osy auta jen dotýkaly. Po opravě (`cut.py`, `channels.py`) projde bez chyb i upozornění.
  - Na jemné síti má 12,4 mil. buněk a potřebuje aspoň dva uzly, na velmi jemné 21,3 mil. a čtyři; extra jemnou žádný
    uzel nevytvoří. K1 je štěrbina 2,3–4 mm od přídě před kolo, síť ji bere jako vzduchovou clonu.
  - Slabá místa auta samotného (soubor se nemění, uživatel o nich ví): střecha klesá 14 až 30° a boky až 48°, meze jsou
    12 a 10°. Pozvolný ostrý konec to na kopii srovnal na 12 a 9° a vířiče pak nejsou potřeba. Podle testu
    `20261228_214110` se proud na střeše trhá už za hrdlem K2 (x ≈ 0) a prostřední řada vířičů (x 142) stojí v odtrženém
    vzduchu, kde nepůsobí; napřed je potřeba vyřešit hrdlo (nižší, delší náběh za ním nebo jiné místo sání). Vůle interiéru je 0,4 mm (Opravit ho posune o 0,9 mm). Dolní hrana přídě má R 1,6 mm
    a automaticky zaoblit nejde, příď by odkryla díly. Ústí K1 leží napůl v hraně podběhu.
- **CFD celého auta:** Test simulací `20261228_214110` prošel, nastavení je ověřené a platí pro všechna auta, dokud se
  nezmění velikosti sítí (otisk). Rychlejší vyhodnocení sil (0,6–1,4 s na iteraci) i export složek
  smykového napětí fungují i ve Fluentu. Jen na napodobenině zatím běžela náhrada a přibrání uzlů.
  Postup (spouští uživatel):
  1. Hotovo: Test simulací.
  2. Hotovo: dávky na jemné síti `20261229_001612` (Model A, A_noVG, B_2, B) a `20261229_124638` (B_2 bez clony), vše
     ustálené. Odpor při 35 m/s 5,25 / 5,52 / 4,03 / 4,03 / 3,99 N, chlazení 19,4 / 19,4 / 17,5 / 17,5 / 17,7 W.
     **Teď:** jedna dávka se stejným autem s vyhlazeným sáním a bez něj.
  3. Dvě nejlepší auta na velmi jemné síti (s výchozími podběhy tři uzly na auto, 10–19 h, `test_exp` čtyři): zůstane
     rozdíl mezi nimi?
  4. Nejlepší auto s Transition SST; Q porovnat s dávkou chlazení při stejném průtoku.
     Vířiče a clony: model duplikovat a v jedné dávce spočítat s nimi a bez nich, potom totéž se strmější zádí.
     Stejně ověřit zaoblenou příď a auto po automatické opravě interiéru proti původnímu tvaru.
  5. Další návrhy na jemné síti; hlavní výsledky do ~10. 1. 2027, ať zbude čas na výrobu (odevzdání 22. 1. 2027).
- **Auta v projektech jsou jen testovací** (uživatel 26. 12. 2026), skutečná auta k porovnání teprve připraví. Celá cesta
  nového modelu (založení, kanály, geometrie, skripty pro cluster) je ověřená na napodobenině.
- **Nový model splňuje pravidlo o interiéru hned po založení** (od 26. 12. 2026): interiér je uprostřed mezi koly 3 mm nad
  deskou, vpředu dosedá na základnu držáku nápravy a při stavbě se musí o ty 3 mm podložit. Vůle ke karoserii je nahoře
  2,4 mm a u podběhů 8,5 mm. Zbývá jen upozornění Šířka (bok odkrytý na 23 % délky), to patří k výchozímu půdorysu.
  S výchozími podběhy projde i nižší poloha (x +26,6, z +2 mm): vůle nahoře 2,3 a u podběhů 2,7 mm.
- **Testovací auta porušují pravidla** (stav 26. 12. 2026, tlačítko Pravidla vpravo nahoře): u C1–C4 interiér vyčnívá
  až o 7 mm do zadního podběhu a o 3–4 mm horními hranami (z 95–116 mm), o 0,5 mm se dotýká zadních kol a u C1–C3
  zasahuje 4 mm do kanálu K2; podobně Model A, B, G a DS. Výpočet to nezastaví: vyčnívající kus se obtéká, kanál je
  v něm volný. U skutečných aut tvar opravit před dávkou (tlačítko Opravit), po opravě se čísla změní.
- **Model B** se zatím počítat nedá: konec K2 je 4 mm od otvoru heatboxu, karoserie proto nejde uzavřít. Neuzavře se
  ani C4, když se mu sání K1 zkusmo přepne na NACA (v projektu má obyčejné).
- **Dávka chlazení `20261220_232338`** (přepočet dávky 19. 12., standardní síť, 35 m/s, τ/80) je kompletní, 27 z 27. S dopočtem
  v čase 26 návrhů (všechny Coupled, žádný nedivergoval), Model A (celý model) skončil ustáleně. Průměr se na 1 %
  neustálil u 4 návrhů; 6 návrhů má okno jen 2,4–2,9 τ, protože iterace trvaly 9–12 s a došel časový rozpočet.
  Q s účinností šroubu (W): O1_up 19,5, O1 19,3, O2 19,2, O2_up 19,1, dlouha_side_kapota 18,6, hbback_back_sides 17,5,
  C3 17,2 … C4 15,6, C1_up 15,4, C1 14,3 … kratka_jen_kapota 11,7. Q roste hlavně s průtokem (O1_up 11,1 g/s, C1 5,0 g/s).
  Odpor D a Q/D v okně chlazení jsou jen odhad (neberou směr a profil proudu na výstupu); skutečný odpor dá CFD auta.
  Na Paretově frontě Q proti D je 10 návrhů: Model B, Model C, hbback_back, C4, dlouha_side, hbback_back_sides,
  dlouha_side_kapota, O2, O1, O1_up. Nahoře je plochá: O1 a O1_up chladí jen o 0,4 a 1,8 % víc než O2 (v mezích
  nejistoty), D mají o 17 a 43 % větší. Na body je výhodný horní konec, protože D je jen část odporu auta: se zbytkem
  odporu 2–8 N při 35 m/s (odhad, stejná karoserie pro všechny) vyjdou O2, O1 a O1_up nejlíp a téměř stejně, Model C
  asi o 10–13 bodů hůř.
- **Další kroky chlazení:** studie kroku τ/40 proti τ/80 (O1_up, O2_up, C1_up) – při rozdílu Q < 1–2 % výchozí τ/40;
  případně úprava sítě u šikmo seříznutých výstupů (stair-step prizmata).

## Boční obrys (od 21. 12. 2026)
- Krajní body horní a spodní křivky jsou nezávislé: kratší křivka se u čela / zádě protáhne úsečkou ke krajnímu bodu
  druhé (šikmý konec na obě strany; `_build_ends`). `xf` / `xr` = skutečná špička karoserie, `ztop` / `zbot` obsahují
  úsečku konce i zaoblení, `ztop_ctrl` / `zbot_ctrl` jen řídicí body. Zaoblení konců = skutečné oblouky R v rozích
  obrysu (`_fillet`) + zúžení v půdorysu (`_plan_round`); svislé konce bez zaoblení dávají stejnou síť jako dřív.
  Spodní hrana čela může mít vlastní poloměr (`side["round_front_low"]`, pole Čelo dole; bez něj stejný jako nahoře).
- Meze bodů (`editor2d.move_side_point` + `side_bounds`) při tažení, v polích x / z, u Přidat bod i dvojkliku: x v mezích
  přesahu ±20 mm, nic pod spodní plochu podvozku (horní body aspoň +1 mm). Sousední body nejméně `SIDE_GAP` 0,2 mm.
- Přilepený spodek (`side["glue_bottom"]`, `side["glue_plate"]` = deska [x od, x do, z spodní, z horní]; v datech obrysu,
  takže stejný tvar i v `cfd_batch.design_of`): nad deskou leží spodní body na její spodní ploše (pole z zamčené, body
  klouzají v x), v přesahu za deskou jdou zvednout (`_glued_knots` přidá uzel na hraně desky), krajní spodní body jen
  ven za hranu desky, zaoblení nesmí spodek zvednout nad deskou. Průřezy pak končí na hraně podvozku
  (`_plate_corner`: spodek rovný do plné šířky, bok svisle, nad deskou aspoň k její horní ploše).
- Podběhy: Bok kreslí obrys v ose (y = 0), ale podběh tvaruje jen bok vně stopy kola (|y| > ~67 mm), kde je průřez
  nižší (výchozí ~18 %) – proto nad kolem někdy nic nezůstalo. Bok teď čárkovaně ukazuje skutečnou výšku boku u kola
  (`Design.arch_track`) a upozorní „nad kolem bez materiálu“ / „kolo shora odkryté“. Parametr Lem blatníku
  (`arches["fender"]`, mm, `_fender`): do R_vnější + lem zůstane karoserie v plné šířce z půdorysu (přechod
  `FENDER_BLEND` 8 mm).
- `default_design` je beze změny (základ i pro staré projekty: bez přilepení, bez lemu). Nové modely dostanou do kořenového
  uzlu `fresh_defaults`: přilepený spodek, těsné podběhy a střechu, která k zádi klesá nejvýš o 11°
  (`Controller._seed_fresh`), po sestavení kolizí i výchozí rozmístění a střechu výš o zdvih interiéru (`_place_fresh`).
  Stejnou karoserii má i nový model z importu chladicí soustavy a stejné podběhy bere automatické umístění při importu.
- **Výchozí podběhy nového modelu** (`FRESH_ARCHES`, rozhodnutí uživatele 28. 12. 2026): Rozšíření oblouku 0, Mezera
  u kola 2, Zaoblení hrany 2 a Lem blatníku 1 mm (dřív 3, 2, 5 a 5). Mezera je přesně na mezi pravidel, na nepřesnost
  tisku a montáže nezbývá nic. Starší projekty zůstávají u `DEFAULT_ARCHES`.

## Průřezy, konec karoserie a odtržení proudu (od 27. 12. 2026)
- **Zadání uživatele:** boční body nesmí přes mez, čistý konec karoserie, v průřezech ostrá hrana i ostré spojení bodů
  a navíc poslední průřez. Kvůli stabilitě se má proud odtrhnout vždy na stejném místě: pozvolný, ale ostrý konec.
- **Půdorys:** body nejdou přes bok podvozku (`plan_limit` ±95 mm) při tažení, v polích ani při přidání. Bod staršího
  projektu za mezí zůstane, dokud se půdorys neupraví; panel ho nabídne srovnat (Srovnat na bok podvozku).
- **Šikmý konec** (`Design.ring_frame`): karoserie se staví z prstenců – průřezů po délce. K šikmému konci se jejich rovina
  postupně natáčí (úsek `TILT_LEN` = 4× šikmost konce) a poslední leží celý v rovině konce: konec je rovná plocha
  s ostrým okrajem. Dřív se svislé prstence pod úsečkou konce jen zplošťovaly v plné šířce a zůstal hrot s přehybem.
  `body_grid` bere jmenovité polohy prstenců (`ring_range`; x bodu dá `ring_x`, opačně `ring_of`), svislé řezy v daném
  x dává jen `slice_grid` (řez kanálů, pravidla, Čelo v Kanálech). Svislé konce mají tvar na bit stejný jako dřív.
- **Koncové průřezy** (`end_sections`): `Design.stations` začíná přídí (u = 0) a končí zádí (u = 1), mezi nimi jsou S1,
  S2 …; `Design.real` = indexy skutečných průřezů. Dokud koncový průřez nikdo neupraví, je automatický (`"auto"`,
  v pásu čárkovaně): bere tvar souseda, karoserii nemění a do projektu se neukládá (`Controller.edit`).
- **Ostré hrany** jsou nepovinné položky průřezu: `"sharp"` (roh v bodě, křivky zůstanou) a `"line"` (rovná úsečka mezi
  body j a j + 1). Hrany sousedních průřezů, které na sebe navazují, jdou podél auta jednou čárou (`_crease_tracks`,
  `Design.creases`). `body_mesh` má podél nich body dvakrát kvůli stínování; kdo potřebuje uzavřenou síť, musí je sloučit
  (`cut` to dělá). Ovládání: pravé tlačítko na bodu nebo čáře v Čele a zaškrtávátka v panelu, pro celé auto Ostrost ve
  všech průřezech, pro celý průřez Vše ostře / Vše plynule.
- **Překmit:** tvar mezi průřezy se prokládá Catmull-Rom. U průřezů těsně vedle sebe (vlastní záď za S7, poměr rozestupů
  přes `CROWD` 9) by překmitl a z karoserie by vyrostl hrot, proto tam má tečny PCHIP.
- **Odtržení proudu** (panel průřezu zádě): `Design.tail` měří na ploše sklon střechy, boků a spodku k zádi; do `TAIL_MAX`
  12° (boky za zadním kolem do `SIDE_MAX` 10°, `tail_max`) má proud vydržet až k hraně. Hrana má být ostrá a zadní stěna
  strmější než `FACE_MIN` 45°. Tlačítko Pozvolný ostrý konec (`gentle_tail`) posune body strmějšího tvaru na mez
  (`tail_guide`) a zruší zaoblení hrany – délka, příď a největší výška i šířka zůstanou, zpět to vrátí jeden krok. Ze 24
  zkoušených tvarů ho dostane pod mez u 23, zbylý (Model B) má strmé přechody mezi samotnými průřezy. Tupější záď, než
  je potřeba, zvětšuje odpor, proto se přísnější mez netýká boku nad kolem.
- **Čáry úhlů** u zádě v Boku a Půdorysu (rozhodnutí uživatele 28. 12. 2026: ve výkresu žádný text s varováním o sklonu,
  jen pár čar): tenké čáry 5, 10, 15, 20 a 30° s číslem úhlu (`_paint_angles`, `Design.tail_angles`). Každá začíná tam,
  odkud je obrys strmější než ona. Kde se popisky nevejdou vedle sebe, zůstane čar míň. Meze ukazuje jen panel průřezu
  zádě.
- **Meze** jsou z literatury: nejmenší odpor zužující se zádě je kolem 12–15°, nad 16° se proud trhá už na jejím začátku;
  Ahmedovo těleso má minimum u 12,5° a zlom u 30°. Hotové výsledky jim odpovídají a boky za kolem zpřísnily (35 m/s,
  směr proudu 4–8 mm od stěny podle sklonu plochy; C1 na třech sítích, C4 a Model A na hrubé):
  - Střecha a bok nad kolem: do 16° se proud nikde neobrací. Na střeše C1 a C4 (až 42°) se obrací od 16–20° (1–5 %
    plochy), nad 20° asi 10 %; u Modelu A, který klesá pozvolněji, až nad 25°.
  - Bok za zadním kolem je citlivější: u C1 a C4 do 10° nic, 10–13° 3–6 % plochy, 16–20° 31–46 % (úplav kola), u Modelu A
    nic do 25°.
  - Je to ustálený RANS s plně turbulentní mezní vrstvou, skutečný model (Re podle délky jen 0,8–1,4 mil.) se může trhat
    dřív. U nového auta zkontrolovat barvu Odtržení proudu ve Vyhodnocení výsledků.
- **Ostré hrany a síť:** okraj zádě síť ve Fluentu zachová (C1: uzly do 0,05 mm od hrany na 80–91 % její délky, zbytek do
  ~1 mm). Hrany podél auta přidají na jemné síti nejvýš 0,4 mil. buněk (všechny průřezy ostré, 6 %), odhad `mesh_cells`
  je nepočítá.

## Interiér v karoserii, podélné čáry a oblá příď (od 28. 12. 2026)
- **Zadání uživatele:** interiér nejde vyosit ze středu; v neprůhledném režimu je červeně vidět, kde přesahuje;
  automatická oprava, která přidá co nejméně odporu; v Průřezech podélné upravovací čáry jako ta středová, tlačítko vlevo
  dole ve 3D; automatické zaoblení a zjemnění přídě. Potom: čáry nesmí být spřažené s průřezy, středový boční obrys ano;
  oboje jde upravovat ve 3D stejně (body, šipky os, dvojklikem nový bod) a v Čele jde hýbat i středovým bodem.
- **Střed auta:** interiér má y vždy 0 (`model.CENTERED`, `collision.MOVABLE`), jde posouvat jen po délce a na výšku.
  Starší projekt s interiérem mimo osu se nezmění, Rozmístění u něj nabídne Vystředit interiér.
- **Přesah** (`interior.outside`) se počítá ve vlákně až po úpravě. Při tažení se kreslí červeně celý interiér: co je
  uvnitř, zakryje karoserie sama. Proužek ve 3D (`FitChip`) píše, o kolik přesahuje, a má tlačítko Opravit, po opravě
  Vrátit.
- **Oprava** (`fit_interior`, 4–11 s): nejdřív to, co odpor nepřidá – posun interiéru po délce a na výšku a těsnější
  podběhy (nejvýš na `FRESH_ARCHES`). Zbytek udělá tvar: body střechy, půdorysu a průřezů se posunou tak, aby vůle byla
  1,5 mm a čelní plocha s vlněním povrchu vzrostly co nejméně; pozvolná záď nesmí začít klesat strměji než `tail_max`.
  - Mezi interiérem a kanálem vždy zůstane stěna aspoň 1 mm (`rules.CH_WALL`, `_wall_points`), blíž ho oprava neposune.
  - Ověřeno na všech 14 testovacích autech: interiér se vejde u 13, čelní plocha vzroste o 0 až 4,9 % (C1 3,6, C4 1,3,
    Model DS 1,1 %) a žádné pravidlo se nezhorší. U Modelu G zůstanou 3 mm v předním podběhu, dozadu interiér nepustí
    kanál K1.
  - Kde záď klesala strmě už předtím, může sklon ještě vzrůst: u C1–C3 střecha ze 42 na 47°, protože interiér nepustí
    dopředu kanál K2. Co lepší poloze brání, píše proužek; u skutečného auta je lepší nechat interiéru místo vpředu.
  - Pozor: s podběhy 2 mm od kola potřebuje auto na jemné síti dva uzly místo jednoho (oddíl CFD celého auta, Kola).
    Zvednutý interiér se při stavbě musí podložit (oprava ho zvedá až o 5 mm).
- **Automatické úpravy** (`MainWindow._auto_start`, `_auto_ready`) běží ve vlákně a vždy jen jedna. Když se návrh nebo
  model mezitím změní, výsledek se zahodí; jinak je to jeden krok zpět (`Controller.set_stages`).
- **Podélné čáry** (`sections["lines"]` = `[{"q", "knots": [[u] nebo [u, η, ζ], …]}]`): q říká, kudy po boku čára vede
  (0 = napojení na půdorys, 1 = osa auta nahoře).
  - Bod s vlastní polohou (η, ζ v normovaných souřadnicích průřezu) karoserii drží, i když se průřezy změní; hýbe se jen
    s bočním obrysem a půdorysem. Volný bod `[u]` nechává tvar podle průřezů. Čára zase nemění průřezy: pás dole
    a oranžová křivka v Čele jsou bez čar, výsledný tvar ukazuje čárkovaná.
  - Posun se mezi body po délce prokládá v milimetrech, takže se karoserie nikde nehne o víc než tažený bod (v procentech
    výšky by posunutí krajního bodu o 5 mm vyboulilo příď až o 40 mm). Mezi čarami plynule přechází, u napojení na půdorys
    a u osy mizí (`line_shift`).
  - Nová čára karoserii nezmění. Mezi už vytaženými dostane tolik bodů, aby povrch zůstal na desetiny mm (`LINE_TOL`,
    při běžném tažení nejvýš 0,8 mm).
  - Oprava interiéru a oblá příď mění průřezy i s čarami: počítají s posuny proti průřezům (`loose_lines`) a výsledek
    převedou zpátky (`firm_lines`). Stejně se při načtení převede starší zápis s posuny (`"pts"`).
  - `profiles(lines=False)` dá tvar bez čar, `Design.to_section` převede místo na povrchu na místo v průřezu.
- **Úpravy ve 3D** (kroky Boční obrys a Průřezy): body bočního obrysu (zelené) a podélných čar (fialové) se táhnou volně,
  nebo za šipku jen podél osy; dvojklik na křivce přidá bod, Delete ho smaže. Stejné šipky mají body průřezů v Úpravě
  sítě. `Viewport3D._handle` říká, který bod je vybraný a ve kterých osách jde hýbat (krajní bod čáry ne po délce,
  přilepený spodek jen po délce), `_grab` a `_put` tažení. Úpravy dat jsou společné s 2D a s panely (`put_side_point`,
  `put_line_point`). Vybraný je vždy jen jeden bod (`ViewState.set`).
- **Čelo:** zelený čtvereček nahoře (dole jen u nepřilepeného spodku) mění výšku bočního obrysu v místě průřezu. Když tam
  obrys nemá do 6 mm bod, tažením nebo dvojklikem vznikne.
- **Oblá příď** (`soft_nose`, 1–2 s): zevnitř přídě se odvalí koule R 25 mm po bočním obrysu, půdorysu a průřezech před
  předním kolem. Kam se nevejde, tam se povrch ubere na její poloměr, jinde zůstane. Popis postupu je v `nose.py`.
  - Hrany mají potom u C1–C4 nahoře R 25, dole R 15 a na bocích R 22 mm (dřív ostré), u klínových přídí 12–16 mm.
    Délka, největší výška a šířka zůstanou a žádné pravidlo se nezhorší; druhé stisknutí už nic nezmění.
  - Spodní hranu omezuje deska podvozku. U Modelu G zůstane ostrá, protože příď desku nepřesahuje – panel to napíše.
  - Krajní průřez Příď pak může mít položku `"free"`: vlastní dolní roh i s přilepeným spodkem. Vliv dolních bodů
    k přednímu kolu plynule mizí (`Design.low_own`, `low_locked`).
  - Hrana se bere jako zaoblená od 8 mm, pod 4 mm jako ostrá (`SOFT`, `SHARP`; měří se na 2 mm délky). Na C1 se proud
    za hranou kapoty s poloměrem kolem 4 mm na jemné síti odtrhl.
- **Síť** se po opravě a zaoblení uzavře u všech aut kromě Modelu B (ten nešel uzavřít ani předtím). Vliv na odpor zatím
  nikdo nespočítal.

## Experimenty: vířiče, vzduchové clony a vyhlazené sání (od 27. 12. 2026)
- **Zadání uživatele:** vířiče kamkoli na auto, aby proud držel až ke konci zádě (kvůli stabilitě) a záď mohla být strmější
  s menším úplavem; velikost automaticky z tloušťky mezní vrstvy; vzduchové clony vpředu; vlastní zjemnění sítě. Záložka
  má být čistá a jednoduchá, další volby do ní nepřidávat: řada má jen polohu x, vzdálenost od osy a šířku, clona jen
  zapnuto / vypnuto.
- **Data** `experiments` = `{"vg": [{"x", "s", "w"}], "curtain": {"on"}, "cowl": {"on"}}`; s = vzdálenost středu řady od osy po povrchu,
  s > 0 = stejná řada i na druhé straně. Do `body_key` nepatří, tvar karoserie se nemění.
- **Vířiče:** trojúhelníkové lamely v protiběžných dvojicích. δ = 1,2 · 0,37 · s / Re_s^0,2 (s po povrchu od přídě,
  35 m/s; 1,2 změřeno na střeše C1 v Convergence study), výška 0,4 δ (1,5–8 mm), délka 3 výšky, sklon ±18°, rozteč
  dvojic asi 7 výšek, tloušťka 0,8 mm (dvě čáry trysky 0,4). Poměry jsou z měření (Godard a Stanislas 2006, Baldacchino
  2018, Lin 2002). Příklad C1: δ 9,8 mm, lamely 3,9 × 11,7 mm, 10 kusů na 120 mm.
  - Přidat řadu = klik ve 3D, potom tažení myší, Delete. Navrhnout dá řadu 8 výšek před místo, kde střecha začne klesat
    víc než o `TAIL_MAX`; na pozvolnější zádi nenavrhne nic. Lamela, pod kterou je podběh, otvor kanálu, ostrá hrana nebo
    jiná řada nebo nad kterou přečnívá hrdlo sání, se vynechá a panel to napíše.
  - Do uzavřené sítě se vloží přesně (`add_vanes`, `owner` −2, `info["vanes"]`): půdorys se vyřízne z povrchu a nad ním se
    postaví stěny. Ověřeno na všech 13 autech z projektů i s kanály a clonou a na 246 náhodně umístěných řadách:
    vložily se všechny lamely a síť zůstala uzavřená (Model B má otevřenou síť i bez vířičů).
- **Clona** je krátký souměrný kanál: sání v rohu přídě (9–14 mm široké, do 22 mm vysoké), štěrbina 3,5 × do 28 mm těsně
  před podběhem podél vnějšího boku kola. Celá se počítá z tvaru přídě. `Design.tubes` = kanály chlazení + clona (to, co se
  vyřízne z karoserie), `Design.channels` jsou dál jen kanály chlazení, takže CFD chlazení se nezmění.
- **Vyhlazené sání** (`cowl.py`, zadání uživatele 29. 12. 2026: „Vyhladit sání do konce“ a oblé hrany vstupu; v panelu
  jen jedno zaškrtávátko pro všechna sací hrdla se stěnou, která vyčnívají aspoň o `MIN_UP` 2,5 mm). Důvod: v dávce
  `20261229_001612` se proud trhal hned na ostrém břitu hrdla K2, 35–70 mm za ním tekl zpátky a pomalá vrstva ležela na
  střeše až do konce zádě.
  - *Obruba:* ven čtvrt elipsy vysoká 28 % ústí (2–5 mm) a třikrát delší, dovnitř 1,1–1,8 mm; otvor sání zůstane stejně
    velký. Podle odhadu (potenciální proudění a Stratfordovo kritérium) se na břitu 1,5 mm proud odtrhne vždy, na elipse
    drží, když ústím projde aspoň polovina vzduchu, který na něj míří. U Modelu B to vychází asi 0,55, u Modelu A jen 0,3.
  - *Hřbet* klesá nejvýš o `SLOPE` 15°, na boku o `SIDE_MAX` 10°, a končí ostře v rovině zadní stěny, nejmíň `STEP` 4 mm
    nad hranou. Když by musel klesat strměji, skončí výš: Model B 18 mm, Model A 41 mm nad zádí (náčrt uživatele se 7 mm
    by chtěl až 19°). Nižší hrdlo = nižší konec. Na boku a na hraně střechy vede po povrchu karoserie (`_follow`), hrdlo
    a jeho zrcadlo u osy auta mají jeden společný hřbet. Stěna nad kanálem je aspoň `COVER` 1,5 mm.
  - Lamely vířičů pod hřbetem se vynechají (Model A a B po čtyřech). Když by hřbet zakryl ústí jiného kanálu, neudělá se
    a panel to napíše. Tvar karoserie (`body_key`) se nemění, takže auto s ním a bez něj má v jedné dávce stejné boxy sítě
    a stejný otisk; počet buněk se nezmění (Model B_2 na jemné síti 12,5 mil.).
  - *Cena:* konec hřbetu zvětší zadní stěnu, u Modelu B_2 o 8 cm² (9 %), u Modelu A o 24 cm² (42 %) – tam může odpor
    i vzrůst a lepší je nejdřív snížit hrdlo (17 mm nad střechou, větší, než vzduch využije).
  - Ověřeno: devět aut a hrdel (střecha, hrana střechy, bok, uprostřed, široké) má uzavřenou síť bez otevřené hrany,
    tvar prošel i 176 náhodných hrdel a pravidla se nezhorší. Uzavřená síť trvá déle (střecha 1,3×, bok 2×). **Ve Fluentu ještě
    neběželo**, přínos ukáže až dávka se stejným autem s hřbetem a bez něj.
- **Pravidla:** vířiče se počítají do rozměrů (na nejširším místě boku proto poruší šířku), clona má pravidlo `clona`
  (kolize s kanálem, interiérem, heatboxem, držákem). Export STL obsahuje obojí.
- **Síť v CFD auta** (`exp_cfd`): bez zjemnění by z víru po 3 cm zbyla asi polovina, s ním si podle odhadu (rozmazání na
  buňkách proti turbulentní vazkosti) na jemné síti udrží 88–99 % síly.
  - Zóna `car_vg`: buňky 0,2–0,4 mm (výška / 12), na všech sítích stejné. Zóna `wall_clona`: jako úzký kanál.
  - Kvádry `ref_exp…`: osminová buňka okolí kolem lamel do 8 výšek za ně a kolem štěrbiny, potom čtvrtinová do 40 výšek
    (nejdál konec auta) a podél kola; na jemné síti 0,48 a 0,95 mm.
  - Auta se stejnou karoserií v jedné dávce dostanou stejné kvádry (`car_batch.same_body`), i to bez vířičů. **Vliv
    vířičů a clon se proto porovnává jen v jedné dávce;** jinak Srovnání varuje (`car_eval.mixed`).
  - `car_solve.py` po načtení sítě porovná plochu `car_vg` a `wall_clona` s geometrií (`fine_parts`); když se ztratí,
    napíšou to výsledky i report testu (`car_eval.fine_text`).
  - Odhad buněk C1 na jemné síti: 6,4 mil., s clonami 7,4, s řadou vířičů 120 mm 8,5, s obojím 9,5. S vířiči nebo
    clonou potřebuje auto dva uzly.
  - Proud pro 3D má pro ně vlastní mřížky `vg` a `jet`, u ústí kanálů `mouth`.
  - Ručně nakreslený kanál od přídě před kolo (K1 v `test_exp`) dostane stejné zjemnění jako clona (`AHEAD`).
- **Co čekat:** na dnešní C1 proud na střeše z velké části drží (obrací se jen na několika procentech plochy), vířiče tam
  můžou odpor i zvýšit. Přínos se čeká u strmější zádě. Clony na skutečných autech mění odpor jen o málo.
- **Stav:** síť s vířiči ve Fluentu běžela napoprvé (test `20261228_214110`, vířičům zůstalo 100 % plochy). Automatická
  clona a porovnání auta s vířiči a bez nich ještě ne.

## Kolize dílů
- Heatbox, interiér a podvozek se nesmí protínat: `Controller.move_part` / `rotate_part` jdou přes `collision.move_limit` / `rotate_limit` (tažení v 2D editoru a kroužky ve 3D spojitě, pole a nabídky skokem na nejbližší volnou polohu). Díl, který už koliduje (starší projekt, jiná platforma), se smí hýbat jen tak, aby se průnik nezvětšil; panel Rozmístění pak ukáže upozornění a tlačítko Odsunout díly z kolize. Pravidlo Uložení dílů hlásí přesné kolize. Interiér drží střed auta, posouvat jde po délce a ve výšce (pole „posun z“ v Boku, tažení
  v Boku a Čele) – dolů ho zastaví deska nebo kola; odsunutí z kolize ho posouvá jen vodorovně.
- Interiér (od 20. 12. 2026 `resources/interier.stp`) má stejný vnější tvar a polohu jako interiér v platformě SAC_2025, liší se spodkem: rovný kanál 50 × 20 mm po celé délce místo stupňovitého (70 mm se zápichy 4 mm na základnu držáků). Základna předního držáku nápravy (|y| < 50, u konce x = −100 jen 3 mm nad deskou) proto interiéru vadí víc: v poloze z platformy v ní leží ~27 mm. Nové modely proto mají (`default_layout`, v datech kořenového uzlu) interiér uprostřed mezi koly a zvednutý, až na základnu dosedne (x +16,6, z +3,0 mm), heatbox x +16,6 mm a střechu o 3 mm výš. Do 26. 12. 2026 dostávaly oba díly x +26,6 mm bez zvednutí a interiér zasahoval 4 mm do zadních podběhů. Starší projekty se nemění; `hb_vepredu` (C1–C4, interiér +45 mm) má interiér 0,5 mm v horní části zadních kol, ukázka `porsche_911` (+26,0 mm) je 0,6 mm v předním držáku.

## Zásady pro práci na projektu
- Netestovat v lokálním Fluentu. Výpočty běží jen na clusteru Chronos.
- Dávky spouští a výsledky stahuje uživatel v aplikaci (chlazení tab Odeslání / Výsledky, auta krok CFD);
  asistent se na cluster nepřipojuje a rozebírá stažená data v `cfd_batches/<id>/`, `cfd_tests/<id>/`, `cfd_auta/<id>/`
  a `cfd_auta_testy/<id>/` – číst ano, neměnit (zkoušky na kopii mimo projekt). Před ostrou dávkou s novými skripty Testovací dávka (chlazení) nebo Test simulací (auto) a rozbor `report.txt` a logů.
- Vydání (commit + push na `main`, uživatelům se nahraje samo) jen na výslovný pokyn uživatele („Ano, vydej“).
  `examples/model_ds.acd`, `examples/testcar.acd` a `examples/test_exp.acd` jsou netrackované soubory uživatele –
  necommitovat (`publikovat.bat` přidává všechny soubory).
- Skripty pro cluster (`remote/*.py`, `*.sh`) jen ASCII (bez diakritiky i v komentářích a logu). V UI se divergence
  píše „diverguje“ / „divergoval“, nikdy „rozešlo se“.
- Ověření GUI bez okna: `QT_QPA_PLATFORM=offscreen` (+ `QT_QPA_FONTDIR=C:/Windows/Fonts`, jinak jsou na snímcích
  čtverečky místo písmen), `MainWindow` počká na `ctrl.platform`, snímek `widget.grab().save(...)`. Na skutečných
  datech dávek zkoušet na kopii (`cfd_batch.LOCAL_ROOT`, `car_batch.LOCAL_ROOT` a `TEST_ROOT` přesměrovat). Zkušební
  skript musí nastavit totéž co `__main__.py` (styl Fusion, písmo Segoe UI 9), jinak ukazuje vady, které v aplikaci nejsou.
  Vzhled ověřit i ve skutečném okně (`QT_QPA_PLATFORM=windows`): 3D okno bez obrazovky nemá OpenGL. Písma přes `ui_font` /
  `mono_font` (seznam jmen v `theme.py`, použije se první nainstalované).
- Panely vpravo (Boční obrys, Půdorys, Průřez) mají posuvnou oblast (`PanelPage(..., scroll=True)`): bez ní se obsah
  vyšší než okno stlačí a pole se překryjí.
- Hesla jen v systémové klíčence (keyring), nikdy do souborů, logů ani nastavení. Adresa clusteru a uživatelské jméno se
  zadávají v aplikaci a ukládají jen v počítači (`local_settings`), ne do kódu, projektu ani repozitáře (`Controller.save`
  je z projektu vynechá). Licenční server ANSYS se v aplikaci nezadává (bere ho Fluent z nastavení clusteru) a do kódu
  ani repozitáře nepatří.
- Projektové soubory uživatele (`chladici_soustavy/*.acd`) neměnit, pokud o to výslovně nežádá.
- Výkon: nepoužívat `QPainterPath.simplified()` na sítích (zamrzne); nepřepočítávat drahé věci během tažení myší;
  kontrola pravidel běží ve vlákně, nejvýš jedna naráz.
- Dávkové soubory `.bat` bez diakritiky (cmd se s UTF-8 a `call :podprogram` splete). Antivirus (Bitdefender)
  blokuje skripty, které hromadně přepisují soubory nebo se kopírují do TEMP – proto instalace v okně (`.pyw`).

---

# Pravidla ŠKODA Aero Challenge V (shrnutí)
Zdroj: https://lu.fme.vutbr.cz/skoda-aero-challenge-v-pravidla/ (stav k 13. 12. 2026). Pořádá Letecký ústav FSI VUT
s ŠKODA AUTO. Cíl: model auta s co nejnižším odporem, co nejúčinnějším chlazením a stabilním přítlakem. Měření
v aerodynamickém tunelu LÚ ve finálový den.

## Tým
1–5 členů, studenti denního bakalářského studia VUT; max. 10 týmů (náhradníci). Účast alespoň jednoho člena na
úvodním briefingu je povinná (jinak diskvalifikace); tam se rozdá startovací balíček (deska + kolečka) a finální pravidla.

## Platforma a model
- Platforma: podvozek (dřevo + 3D tištěné uchycení náprav s koly), interiér (3D tisk), chlazení (3D tištěná krychle
  – heatbox). CAD platformy ve STEP.
- **Platformu nelze upravovat** – kromě úprav nutných k připevnění modelu a **zakrytí nepotřebných otvorů v heatboxu**.
  Barvy a nálepky lze.
- Karoserie: výroba a materiál libovolné; musí vydržet proud vzduchu i teplo z heatboxu (nedeformovat se, nekmitat).
  Model podezřelý z rozkmitání / rozpadnutí může být vyřazen. **Aktivní aerodynamické prvky jsou zakázané.**

## Rozměrová pravidla
- Přesah max. **20 mm dopředu a dozadu** za přední a zadní hranu podvozku.
- Na bocích **zarovnán s bokem podvozku**; nesmí přečnívat **pod spodní plochu** podvozku.
- Výška neomezená, ale model se musí vejít do tunelu.
- **Kola nesmí být zakrytá** (z boku viditelná); mezera kolo–model **alespoň 2 mm**.
- Interiér musí být celý uvnitř karoserie („opsán“), poloha volitelná, pevně spojen s podvozkem a karoserií;
  **delší šikmá plocha interiéru míří dopředu**.

## Heatbox
- Imituje zdroj tepla (motor, baterie); může být kdekoli, nesmí porušit rozměrová pravidla.
- Otvory v heatboxu slouží pro přívod a odvod chladicího vzduchu k topnému tělesu. Heatbox nesmí být upraven,
  **nepotřebné otvory lze zakrýt**.
- Kabeláž se vede k vyznačeným otvorům v podvozku a ven spodkem modelu; nové otvory pro kabeláž jen o velikosti
  kabeláže.
- Topný člen: **hliníkový blok s topným tělesem a snímačem teploty** (v modelu `hbinside_block`). Šroub M5×45 a dráty
  jsou součástí sestavy; otvory pro dráty a šroub se v CFD berou jako utěsněné, kanály vedou jen do otvorů Ø16
  (4 boky + vršek).

## Bodování (max. 180 b)
Součet: odpor 50 + chlazení 50 + aerodynamická nestabilita 50 + design 15 + projekt 15. Body na 1 desetinné místo.
Při shodě rozhoduje pořadí v designu, pak v projektu. Výhra: mimořádná stipendia.

| Kategorie | Měří se | Body |
|---|---|---|
| **Odpor** | Síla D [N] podélně, dva snímače (stand + model v místě náprav), střední hodnota součtu za 30 s, při **25, 35 a 45 m/s**; výsledek = **součet D ze všech tří rychlostí** | `D_min / D_tým · 50` |
| **Chlazení** | **Výkon P [W] topného tělesa potřebný k udržení bloku na 60 °C** při konstantní rychlosti proudu (rychlost není uvedena), střední hodnota za 30 s | `P_tým / P_max · 50` (víc odvedeného tepla = víc bodů) |
| **Aerodynamická nestabilita** | Vztlak L [N] na přední a zadní nápravě (30 s průměr); poměr přední/zadní v % při jednotlivých rychlostech; výsledek = **rozptyl tohoto poměru přes rychlosti** | `N_min / N_tým · 50` |
| **Design** | Hodnotí odborníci ŠKODA a LÚ ve finálový den | max. 15 |
| **Projekt** | Prezentace řešení a předpokládaných vlastností před porotou | max. 15 |

Důsledky pro návrh: body za odpor i chlazení jsou poměrné k nejlepšímu týmu (ne lineární v rozdílu), takže
poměrné zlepšení odporu i chlazení váží stejně. Více vzduchu heatboxem zvyšuje P, ale vnitřní proudění přidává
odpor; cílem je co nejvíc tepla odvedeného na jednotku přidaného odporu. Nestabilita penalizuje, když se poměr
přítlaku mezi nápravami mění s rychlostí.

## Termíny
- Odevzdání modelu: **22. 1. 2027 do 18:00** (budova C3a, k rukám pořadatele); kontrola pravidel nejpozději do 22. 1. 2027.
- Opravné odevzdání: **27. 1. 2027 do 12:00**. Model, který ani ve finálový den nesplní rozměry, je vyřazen.
- Datum finálového dne v pravidlech zatím není.

## Nejasnosti v pravidlech (ověřit u pořadatelů)
- Při jaké rychlosti a teplotě okolí se měří chlazení.
- Letošní mezera pod koly a poloha auta v tunelu; jestli snímače přenášejí i moment a v jaké výšce auto drží.
- U nestability je vztlak popsán „v příčném směru“ (pravděpodobně myšleno svisle).
- Pravidla nic neříkají o CFD ani o limitech velikosti vstupních / výstupních otvorů.
