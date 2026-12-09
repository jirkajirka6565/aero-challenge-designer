# Aero Challenge Designer

Návrh karoserie a chladicí soustavy pro ŠKODA Aero Challenge (PySide6 + PyVista).

## Instalace (jednou)

Potřebuješ jen **Python 3.10 nebo novější** (https://www.python.org/downloads/, při instalaci zaškrtni „Add python.exe to PATH“). Všechno ostatní zařídí instalace.

1. Stáhni instalaci: **[Instalace Aero Challenge Designer.pyw](https://github.com/jirkajirka6565/aero-challenge-designer/raw/main/Instalace%20Aero%20Challenge%20Designer.pyw)** a ulož ji do složky, kam chceš aplikaci dát. Může to být i složka se starší verzí.
2. Dvojklikem ji spusť. Otevře se okno instalace:
   - zkontroluje **Git** a když chybí, nabídne ho nainstalovat (Windows se zeptají na povolení),
   - stáhne aplikaci z GitHubu do nové podsložky **Aero Challenge Designer** (bez přihlašování, repozitář je veřejný),
   - nainstaluje knihovny a ověří, že vše funguje,
   - vytvoří zástupce **Aero Challenge Designer** s ikonou: ve složce aplikace, na ploše a v nabídce Start.
3. Aplikaci spouštěj zástupcem, nebo souborem `Spustit Aero Challenge Designer.pyw` ve složce aplikace.
4. Pro výpočty na clusteru vyplň v aplikaci (*CFD chladicí soustavy → Odeslání*) server, uživatele a licenční server ANSYS. Ukládají se jen ve tvém počítači.

Máš-li starší verzi, přesuň si z ní do nové složky svoje projekty `.acd` a složku `cfd_batches`. Starou složku pak můžeš smazat.

Instalace nic stávajícího nepřepisuje. Když ji spustíš znovu, třeba přímo ve složce aplikace, jen ověří a doinstaluje, co chybí, a obnoví zástupce.

## Aktualizace

Aplikace se aktualizuje sama:

- **Při spuštění** zkontroluje GitHub. Když je tam novější verze, nahraje ji (a případně doinstaluje knihovny) a spustí se znovu.
- **Za běhu** kontroluje každých 30 minut. Nová verze se nabídne lištou nahoře s tlačítkem **Aktualizovat a restartovat**. Rozpracovaný projekt se předtím nabídne k uložení.
- Ručně: *Nápověda → Zkontrolovat aktualizace*. Aktuální verze je v *Nápověda → O aplikaci*.

Když máš u sebe upravený soubor z repozitáře (třeba projekt v `chladici_soustavy/`) a nová verze ho také mění, tvoje verze se před aktualizací uloží vedle jako `jméno.lokalni-RRRRMMDD-HHMM.acd`.

Vlastní projekty si ukládej mimo složky repozitáře nebo pod novým jménem. Výsledky CFD (`cfd_batches/`) se do repozitáře nenahrávají.

## Vydání nové verze (vývojář)

Spusť `publikovat.bat`, napiš krátký popis změn a skript je nahraje na GitHub. Vývojářský počítač má ve složce soubor `.dev`, takže se u něj nic nepřepisuje samo.
