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
| `geometry.py` | Parametrická karoserie: boční obrys, půdorys, průřezy, podběhy; `Design` (návrh), `body_key()` pro paměť odvozených tvarů. |
| `channels.py` | Kanály (trubice): osa, rámce, průřezy, NACA sání, zrcadlení, napojení na otvory heatboxu (`heatbox_ports`). Sestavené kanály se pamatují (`_BUILT`). |
| `model.py` | Projekt `.acd` (JSON), modely, historie kroků se odbočkami, rozpracované změny, undo/redo. |
| `editor2d.py`, `viewport3d.py`, `widgets.py`, `mainwindow.py` | 2D editor (Bok / Půdorys / Čelo), 3D pohled, panely, hlavní okno. |
| `rules.py` | Kontrola geometrických pravidel soutěže (rozměry, kola, interiér, heatbox, kanály). |
| `cut.py` | Vyříznutí kanálů z karoserie (implicitní pole), NACA rampa. Zobrazení `cut()` = přibližná pole s přesahem stěn (síť neuzavřená). Export STL `closed_body()` = přesná vzdálenost od sítí (VTK), zjemnění karoserie u řezu, sešití švů (`stitch`) → uzavřená síť (ověřeno na všech projektech; neuzavře se jen kanál, který vede sám přes sebe). |
| `pose.py` | Poloha a otočení heatboxu / interiéru v návrhu. |
| `collision.py` | Kolize heatboxu, interiéru a podvozku (deska, držáky, kola s nápravami): přesná znaménková vzdálenost od sítí (mřížka trojúhelníků + pseudonormály, vnitřek z paprsků), heatbox = plná krychle + šroub. Posun / otočení dílu se zastaví v dotyku (přesah `TOL` 0,1 mm), při tažení klouže; `resolve` odsune díl z kolize, `default_layout` = výchozí rozmístění bez kolizí. Staví se na pozadí po načtení platformy (~3 s). |
| `cooling_cfd.py`, `cfd_heatbox.py` | Geometrie pro CFD vnitřního proudění: stěny kanálů, vstupy/výstupy, skořepina heatboxu, vnitřní díly (`inner_parts`: hotend, dráty, šroub), bod tekutiny (`fluid_point`), vlastnosti vzduchu (`air_props`). |
| `cfd_batch.py`, `cfd_send.py`, `cluster.py`, `remote/` | Dávky na cluster Chronos (SSH/SFTP), skripty Fluent Meshing (`mesh.py`) a solveru (`solve.py`), `run_item.sh`, `worker.sh`. |
| `cfd_rerun.py` | Přepočet stažených výsledků s novým heatboxem: z dávky vezme `geometry/system.stl` (stěny kanálů, vstupy, výstupy) a polohu heatboxu (`hb_frame`, u starších dávek ze skořepiny ve STL), heatbox nahradí současným modelem a připraví novou tepelnou dávku (`batch["source"]`, `case["source"]`). Tlačítko Přepočítat s novým heatboxem v Nastavení, dialog `cfd_send.RerunDialog` (návrhy, rychlosti, síť, uzly). Tlačítko **Přepočítat** v Odeslání (`recompute`, jen dávky s novým heatboxem – `batch_compatible`): stejná dávka znovu jako nová dávka (`source.kind = "prepocet"`) se stejnými návrhy, rychlostmi, nastavením a sítí, ale s aktuálním heatboxem, skripty i jejich parametry; nová síť i výpočet, původní výsledky zůstanou. |
| `cfd_results.py` | Tab Výsledky: stažení, srovnání (tepelné: Q, G, h̄, ε, T výstupu, Q/D; starší průtokové: K, φ, ṁ, u ve středu HB), řezy heatboxem (i teplota), mapa tepelného toku po hotendu, proudnice (rychlost / teplota). |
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
  opatrněji (`TRANSIENT["retry"]`: krok ½, 10 iterací, omezený 2. řád, explicitní relaxace 0,5, náběh 0,5 τ, okno 2 τ,
  v časovém rozpočtu `budget_s` 20 h); když diverguje i tak, platí ustálený výsledek (`cases[].transient_failed`).
  `"diverged": true` = ani ustálené řešení nešlo obnovit. Aplikace (`cfd_results.effective_case`) u starších
  divergovaných výsledků vezme ustálené hodnoty z `cases[].steady` (řezy, hotend, proudnice z nich nezobrazí); Spustit /
  dopočítat divergované hotové návrhy spočítá znovu (`retry_items`, `bad` ve stavu dávky = NaN / diverged v summary.json).
  Ustálené Q bývá o 0–6 % nižší než časový průměr.
- Fluent 2025 R1: `surface_integrals.get_*` přes víc zón vrací navíc i součet / průměr (další klíč) – `solve.py` bere jen požadované zóny (`_only`, výsledky mají `thermal.sum_fixed`). Dávky bez `sum_fixed` (do 15. 12. 2026) mají `q_hot` a `area_hot_m2` dvojnásobné; aplikace je opraví podle součtu `q_zones` (`cfd_results.thermal_metrics`, poměr ~2).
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

## Kolize dílů
- Heatbox, interiér a podvozek se nesmí protínat: `Controller.move_part` / `rotate_part` jdou přes `collision.move_limit` / `rotate_limit` (tažení v 2D editoru a kroužky ve 3D spojitě, pole a nabídky skokem na nejbližší volnou polohu). Díl, který už koliduje (starší projekt, jiná platforma), se smí hýbat jen tak, aby se průnik nezvětšil; panel Rozmístění pak ukáže upozornění a tlačítko Odsunout díly z kolize. Pravidlo Uložení dílů hlásí přesné kolize. Interiér jde posouvat i ve výšce (pole „posun z“ v Boku, tažení
  v Boku a Čele) – dolů ho zastaví deska nebo kola; odsunutí z kolize ho posouvá jen vodorovně.
- Interiér (od 20. 12. 2026 `resources/interier.stp`) má stejný vnější tvar a polohu jako interiér v platformě SAC_2025, liší se spodkem: rovný kanál 50 × 20 mm po celé délce místo stupňovitého (70 mm se zápichy 4 mm na základnu držáků). Základna předního držáku nápravy (|y| < 50, u konce x = −100 jen 3 mm nad deskou) proto interiéru vadí víc: ve výchozí poloze v ní leží ~27 mm → nové modely dostanou rozmístění z `default_layout` (interiér i heatbox x +26,6 mm; se starým interiérem bylo +4,7 mm) v datech kořenového uzlu. Starší projekty se nemění; `hb_vepredu` (C1–C4, interiér +45 mm) má interiér 0,5 mm v horní části zadních kol, ukázka `porsche_911` (+26,0 mm) je 0,6 mm v předním držáku.

## Zásady pro práci na projektu
- Netestovat v lokálním Fluentu. Výpočty běží jen na clusteru Chronos.
- Hesla jen v systémové klíčence (keyring), nikdy do souborů, logů ani nastavení. Adresa clusteru a licenčního
  serveru ANSYS se zadává v aplikaci a ukládá jen lokálně (ne do kódu ani repozitáře).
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
