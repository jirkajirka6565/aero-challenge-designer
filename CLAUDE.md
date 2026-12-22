# Aero Challenge Designer – projekt pro ŠKODA Aero Challenge V

Desktopová aplikace (Python, PySide6 + PyVista/VTK, gmsh pro STEP) pro návrh karoserie modelu auta a jeho
chladicí soustavy (vzduchové kanály k heatboxu) a pro CFD výpočty chlazení na clusteru Chronos (ANSYS Fluent).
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
| `geometry.py` | Parametrická karoserie: boční obrys, půdorys, průřezy, podběhy; `Design` (návrh), `body_key()` pro paměť odvozených tvarů. Podrobnosti bočního obrysu v oddílu Boční obrys. |
| `channels.py` | Kanály (trubice): osa, rámce, průřezy, NACA sání, zrcadlení, napojení na otvory heatboxu (`heatbox_ports`). Sestavené kanály se pamatují (`_BUILT`). |
| `model.py` | Projekt `.acd` (JSON), modely, historie kroků se odbočkami, rozpracované změny, undo/redo. |
| `editor2d.py`, `viewport3d.py`, `widgets.py`, `mainwindow.py` | 2D editor (Bok / Půdorys / Čelo; meze bodů obrysu `move_side_point` / `side_bounds`), 3D pohled, panely, hlavní okno. |
| `rules.py` | Kontrola geometrických pravidel soutěže (rozměry, kola, interiér, heatbox, kanály). |
| `cut.py` | Vyříznutí kanálů z karoserie (implicitní pole), NACA rampa. Zobrazení `cut()` = přibližná pole s přesahem stěn (síť neuzavřená). Export STL `closed_body()` = přesná vzdálenost od sítí (VTK), zjemnění karoserie u řezu, sešití švů (`stitch`) → uzavřená síť (ověřeno na všech projektech; neuzavře se jen kanál, který vede sám přes sebe). |
| `pose.py` | Poloha a otočení heatboxu / interiéru v návrhu. |
| `collision.py` | Kolize heatboxu, interiéru a podvozku (deska, držáky, kola s nápravami): přesná znaménková vzdálenost od sítí (mřížka trojúhelníků + pseudonormály, vnitřek z paprsků), heatbox = plná krychle + šroub. Posun / otočení dílu se zastaví v dotyku (přesah `TOL` 0,1 mm), při tažení klouže; `resolve` odsune díl z kolize, `default_layout` = výchozí rozmístění bez kolizí. Staví se na pozadí po načtení platformy (~3 s). |
| `cooling_cfd.py`, `cfd_heatbox.py` | Geometrie pro CFD vnitřního proudění: stěny kanálů, vstupy/výstupy, skořepina heatboxu, vnitřní díly (`inner_parts`: hotend, dráty, šroub), bod tekutiny (`fluid_point`), vlastnosti vzduchu (`air_props`). |
| `cfd_batch.py`, `cfd_send.py`, `cluster.py`, `remote/` | Dávky na cluster Chronos (SSH/SFTP), skripty Fluent Meshing (`mesh.py`) a solveru (`solve.py`), `run_item.sh`, `worker.sh`. |
| `cfd_rerun.py` | Přepočet stažených výsledků s novým heatboxem: z dávky vezme `geometry/system.stl` (stěny kanálů, vstupy, výstupy) a polohu heatboxu (`hb_frame`, u starších dávek ze skořepiny ve STL), heatbox nahradí současným modelem a připraví novou tepelnou dávku (`batch["source"]`, `case["source"]`). Tlačítko Přepočítat s novým heatboxem v Nastavení, dialog `cfd_send.RerunDialog` (návrhy, rychlosti, síť, uzly). Tlačítko **Přepočítat** v Odeslání (`recompute`, jen dávky s novým heatboxem – `batch_compatible`): stejná dávka znovu jako nová dávka (`source.kind = "prepocet"`) se stejnými návrhy, rychlostmi, nastavením a sítí, ale s aktuálním heatboxem, skripty i jejich parametry; nová síť i výpočet, původní výsledky zůstanou. |
| `cfd_test.py` | Testovací dávka (tlačítka **Testovací dávka** a **Stáhnout výsledek testu** v Odeslání): první zaškrtnutý návrh na prvním zaškrtnutém volném uzlu, hrubá síť, jedna rychlost (35 m/s), zkrácený ustálený výpočet (300 iterací) a krátký dopočet (τ/20, okno 0,5 τ vynuceně prodloužené na 1,5 τ, ve 3. kroku průměru umělá divergence → obnova ustáleného řešení ze zálohy a opatrné opakování; `TEST` v solve.py, ~1 h, limity MESH_TIMEOUT 2 h, SOLVE_TIMEOUT 4 h). Na clusteru `~/SKODA/_test/<id>/`, lokálně `cfd_tests/<id>/` (není v gitu ani ve Výsledcích): `cluster/` stažené logy, summary.json, `probe.json` (co Fluent umí a jak je nastaven po nastavení, po přepnutí do času, po nastavení dopočtu a na konci), `env.txt` (uzel, jádra, Fluent, numpy, limity, zátěž), exporty; `report.txt` vyhodnocení (OK / POZOR / CHYBA). Podklad pro rozbor před ostrou dávkou. |
| `cfd_results.py` | Tab Výsledky: stažení, srovnání (tepelné: Q, G, h̄, ε, T výstupu, Q/D; starší průtokové: K, φ, ṁ, u ve středu HB), řezy heatboxem (i teplota; přepínač Síť výpočtu, lupa a kolečko myši), mapa tepelného toku po hotendu, proudnice (rychlost / teplota). |
| `cooling_import.py`, `inventor_io.py` | Import chladicí soustavy z Inventoru / STEP do kanálů. |
| `updater.py`, `shortcuts.py`, `local_settings.py` | Aktualizace, zástupci, nastavení jen pro tento počítač (QSettings). |

## CFD chladicí soustavy (současný stav – tepelný výpočet, fáze 1)
- Vnitřní proudění **s přenosem tepla**: vstupy (otvory v karoserii) → kanály → heatbox s hotendem → výstupy.
  Vnější obtékání karoserie se zatím nepočítá (plánováno později).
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

## Rozpracováno (stav 22. 12. 2026) – odsud navázat
- **Běží dávka `20261220_232338`** = Přepočítat dávky 19. 12. (27 návrhů, standardní síť, 35 m/s, dopočet auto, τ/80,
  okno 3 τ, skripty z 429fed9 s pojistkami). Staženo během výpočtu 21. 12. ~15:50: 12 hotových, 13 počítá (7 z nich
  už má průběžný ustálený výsledek – ve Výsledcích „dopočet běží“), 2 ve frontě (`import_dlouha_side`,
  `model_a_platforma`). Žádný hotový dopočet nedivergoval, ani model_c / model_c_wide a další sítě se stair-step
  prizmaty (minule divergovaly) – všechny Coupled, `avg_converged`. U sítí se stair-step prizmaty zkrátil časový rozpočet
  okno pod 3 τ (c3 2,4 τ, dlouha_side_kapota 2,8 τ; ustálený výpočet ~5 h, pak „zbývá 15 h → nejvýš 258 kroků“).
- Průběžné pořadí (Q s účinností šroubu, W): O1_up 19,5, O1 19,25, O2 19,2, O2_up 19,1, dlouha_side_kapota 18,6,
  C3 17,2, Model A 16,7 … kratka_jen_kapota 11,7. Q/D nejlepší Model C 188 a Model B 185 (O1_up 59). ε 0,04–0,09
  (vzduch se ohřeje o 2–3,5 K; ε ≈ 1 − exp(−h·A/(ṁ·cp)), hotend má jen ~20–25 cm²).
- Další kroky: (1) po doběhnutí stáhnout znovu a rozebrat (pořadí Q, Q/D, ε, srovnání s dávkou 19. 12. – tam dopočty
  běžely se SIMPLE; jejich ustálené Q je proti dnešnímu časovému průměru jen o 0–2 % nižší, např. O1_up 19,50 / 19,51,
  O2 18,85 / 19,17; okna kratší než 3 τ); (2) studie kroku τ/40 proti τ/80 (O1_up, O2_up,
  C1_up) – při rozdílu Q < 1–2 % výchozí τ/40 (poloviční cena, okno se vejde do rozpočtu); (3) případně úprava sítě
  u šikmo seříznutých výstupů (stair-step prizmata); (4) fáze 2: vnější obtékání karoserie.

## Boční obrys (od 21. 12. 2026)
- Krajní body horní a spodní křivky jsou nezávislé: kratší křivka se u čela / zádě protáhne úsečkou ke krajnímu bodu
  druhé (šikmý konec na obě strany; `_build_ends`). `xf` / `xr` = skutečná špička karoserie, `ztop` / `zbot` obsahují
  úsečku konce i zaoblení, `ztop_ctrl` / `zbot_ctrl` jen řídicí body. Zaoblení konců = skutečné oblouky R v rozích
  obrysu (`_fillet`) + zúžení v půdorysu (`_plan_round`); svislé konce bez zaoblení dávají stejnou síť jako dřív.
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
- `default_design` je beze změny (základ i pro staré projekty: bez přilepení, bez lemu). Nové modely dostanou
  `fresh_defaults` (přilepený spodek, lem 5 mm) do kořenového uzlu (`Controller._seed_fresh`).

## Kolize dílů
- Heatbox, interiér a podvozek se nesmí protínat: `Controller.move_part` / `rotate_part` jdou přes `collision.move_limit` / `rotate_limit` (tažení v 2D editoru a kroužky ve 3D spojitě, pole a nabídky skokem na nejbližší volnou polohu). Díl, který už koliduje (starší projekt, jiná platforma), se smí hýbat jen tak, aby se průnik nezvětšil; panel Rozmístění pak ukáže upozornění a tlačítko Odsunout díly z kolize. Pravidlo Uložení dílů hlásí přesné kolize. Interiér jde posouvat i ve výšce (pole „posun z“ v Boku, tažení
  v Boku a Čele) – dolů ho zastaví deska nebo kola; odsunutí z kolize ho posouvá jen vodorovně.
- Interiér (od 20. 12. 2026 `resources/interier.stp`) má stejný vnější tvar a polohu jako interiér v platformě SAC_2025, liší se spodkem: rovný kanál 50 × 20 mm po celé délce místo stupňovitého (70 mm se zápichy 4 mm na základnu držáků). Základna předního držáku nápravy (|y| < 50, u konce x = −100 jen 3 mm nad deskou) proto interiéru vadí víc: ve výchozí poloze v ní leží ~27 mm → nové modely dostanou rozmístění z `default_layout` (interiér i heatbox x +26,6 mm; se starým interiérem bylo +4,7 mm) v datech kořenového uzlu. Starší projekty se nemění; `hb_vepredu` (C1–C4, interiér +45 mm) má interiér 0,5 mm v horní části zadních kol, ukázka `porsche_911` (+26,0 mm) je 0,6 mm v předním držáku.

## Zásady pro práci na projektu
- Netestovat v lokálním Fluentu. Výpočty běží jen na clusteru Chronos.
- Dávky spouští a výsledky stahuje uživatel v aplikaci (tab Odeslání / Výsledky); asistent se na cluster nepřipojuje
  a rozebírá stažená data v `cfd_batches/<id>/` a `cfd_tests/<id>/` – číst ano, neměnit (zkoušky na kopii mimo
  projekt). Před ostrou dávkou s novými skripty Testovací dávka a rozbor jejího `report.txt` a logů.
- Vydání (commit + push na `main`, uživatelům se nahraje samo) jen na výslovný pokyn uživatele („Ano, vydej“).
  `examples/model_ds.acd` je netrackovaný soubor uživatele – necommitovat.
- Skripty pro cluster (`remote/*.py`, `*.sh`) jen ASCII (bez diakritiky i v komentářích a logu). V UI se divergence
  píše „diverguje“ / „divergoval“, nikdy „rozešlo se“.
- Ověření GUI bez okna: `QT_QPA_PLATFORM=offscreen` (+ `QT_QPA_FONTDIR=C:/Windows/Fonts`, jinak jsou na snímcích
  čtverečky místo písmen), `MainWindow` počká na `ctrl.platform`, snímek `widget.grab().save(...)`. Na skutečných
  datech dávek zkoušet na kopii (`cfd_batch.LOCAL_ROOT` přesměrovat).
- Panely vpravo (Boční obrys, Půdorys, Průřez) mají posuvnou oblast (`PanelPage(..., scroll=True)`): bez ní se obsah
  vyšší než okno stlačí a pole se překryjí.
- Hesla jen v systémové klíčence (keyring), nikdy do souborů, logů ani nastavení. Adresa clusteru se zadává
  v aplikaci a ukládá jen lokálně (ne do kódu ani repozitáře). Licenční server ANSYS se v aplikaci nezadává (bere ho
  Fluent z nastavení clusteru) a do kódu ani repozitáře nepatří.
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
- U nestability je vztlak popsán „v příčném směru“ (pravděpodobně myšleno svisle).
- Pravidla nic neříkají o CFD ani o limitech velikosti vstupních / výstupních otvorů.
