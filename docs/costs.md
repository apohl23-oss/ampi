# Print costs

The G-code check works out what a print costs: from the print time and the grams of each filament in the file, the
printer it is checked for and the prices under *Settings → Print costs*. It shows the same card for a file you
upload and for a file that is already on a printer (*Check* in the printer's file list), so a print sent earlier can be
priced again at any time.

AMPI comes with demo prices researched in December 2026. They are a starting point, not a quote: replace them with
what you pay. The [project site](https://apohl23-oss.github.io/ampi/#price) has the same calculator with these demo
prices, to try without installing AMPI (`website/costs.js`, data from `contrib/build_site_costs.py`; a test makes
sure it prices exactly like AMPI).

## What is counted

| Position | How | Per |
|---|---|---|
| Filament | grams × price per kg of the material; the spool's own price when the filament comes from a spool whose price you entered | piece |
| Electricity | average power of the printer × print time × price per kWh; a bed from 80 °C on (ABS, ASA, PC) uses the printer's hot-bed power | piece |
| Machine | print time × depreciation per hour (list price ÷ service life) | piece |
| Wear parts | print time × wear per hour (nozzles, plates, belts, PTFE, fans, filters); × the abrasive factor for carbon or glass fibre filaments | piece |
| AI monitoring | one image check per check interval of the image recognition × the price of one check; only for printers with image recognition | piece |
| Misprint allowance | a percentage of filament, electricity, machine, wear and AI | piece |
| Labour | (preparation per order + finishing per piece) × hourly rate | order + piece |
| Packaging, shipping, setup fee | fixed amounts | order |

Then: **cost price** (the sum) + **markup** = **net**, at least the minimum net price per order (the card shows a
*Minimum price* row when it applies); + **VAT** = **gross**, rounded up to the chosen step (for example 0.10; *no
rounding* rounds to the cent). Net and VAT are worked out back from the rounded gross price, so the three always add
up. With *Small business* (for example the German § 19 UStG) no VAT is charged or shown. With several pieces the
card marks the per-piece positions with "× 3 pieces".

The card shows every position with how it came about, and lets you change the quantity, the markup and the currency
for this one estimate. When the slicer wrote its own filament cost into the file (`; total filament cost =` in
PrusaSlicer, OrcaSlicer and Bambu Studio), the card shows it for comparison: it is in the currency of the slicer's
filament profiles, which AMPI cannot know.

## Currencies

Prices are entered in one currency (EUR, USD, GBP, CHF, PLN, CZK, DKK, SEK, NOK, JPY, CAD, AUD or CNY) and can be
shown in another. Changing the currency of the prices converts every amount with the exchange rates, so nothing you
entered is lost; *Load the demo prices* replaces them with the demo prices of that currency instead (the printer
values and the exchange rates stay). EUR and GBP have their own filament prices from shops in that currency; every
other currency, USD included, converts the euro prices. Electricity and VAT have their own demo values for each
currency. When the card shows another currency than the prices, the rounding step is converted too and brought to a
round step (10 yen become 0.05 US dollars).

The exchange rates are the euro reference rates of the European Central Bank. AMPI ships the rates of
16 December 2026 and fetches current ones only when you press *Fetch the ECB's current rates*
(`https://www.ecb.europa.eu/stats/eurofxref/eurofxref-daily.xml`, published around 16:00 CET on working days, free to
use with the source named). AMPI does not go online for prices on its own.

## Demo values and where they come from

All researched in December 2026. Estimates are marked as such in `ampi/cost_presets.py`.

- **Filament** (per kg, regular list prices of 1 kg spools between budget brands and Bambu Lab, Polymaker and
  Prusament): EU prices from 3DJake Germany and the Bambu Lab EU store, UK prices from 3DJake UK (partly converted
  where a UK shop had no listing). US shops could not be reached from Europe during the research, so the US prices
  are converted euro prices: replace them with what your shop asks. Example: PLA 18 €/kg, PETG 17.50 €/kg,
  ASA 22 €/kg, PC 40 €/kg, PA-CF 80 €/kg.
- **Electricity** (household, all taxes): Eurostat `nrg_pc_204` for 2026-S1 (Germany 0.36 €/kWh), the Ofgem price cap
  for Q4 2026 (0.26 £/kWh), EIA *Electric Power Monthly* table 5.6.A for September 2026 (US average 0.18 $/kWh),
  ElCom for Switzerland.
- **Printer power** (average while printing, not the rated maximum): power-meter readings from the Bambu Lab forum,
  Reddit and reviews where they exist (X1C 100 W with PLA, A1 mini 80 W, H2D 155 W), else estimates from similar
  printers (Snapmaker U1, FlashForge Creator 5). Rated power is far higher than the average: the bed heats up once and
  then only holds its temperature.
- **Depreciation**: regular list prices of the manufacturers' stores (not the Christmas sales running in December
  2026) divided by the service life print farms assume (3,500 to 8,000 hours depending on the printer). The X1C is
  no longer sold new; P2S, H2S and Creator 5 are estimates.
- **Wear parts**: prices and typical life of nozzles, hotends, PEI plates, belts, PTFE tubes, fans, AMS feeders and
  filters, about 0.05 € per print hour. Carbon or glass fibre filaments wear a brass nozzle several times faster;
  the demo multiplies all wear parts by 3 for them (*Wear factor for abrasive filament*).
- **VAT**: the standard rate of the country that uses the currency most (EUR: Germany 19 %, GBP 20 %, CHF 8.1 %);
  the US has no VAT, and its sales tax differs by state, so it is 0 % for USD. Canada: GST only.
- **AI checks**: about 0.0002 to 0.02 US dollars for one camera image and a short answer with current cloud models
  (official price pages of OpenAI, Anthropic, Google, OpenRouter and Mistral); a local model only uses electricity.
  The demo value is 0.002 € per check.
- **Labour and allowances**: typical values of print services and print-farm guides: 20 € per hour (hobby; services
  charge 40–60), 10 minutes preparation per order, 5 minutes finishing per piece, 10 % misprint allowance, 30 %
  markup.

## Your own values

- *Settings → Print costs*: every price, the currency, VAT, rounding and the values per printer. Empty printer fields
  use the researched values of the model, shown in grey.
- *Filament → a spool → Price of the spool*: what you paid, with its currency (preset: the currency of the print
  costs). AMPI then prices the grams from that spool by it (the price ÷ the spool size, converted into the currency of
  the print costs), as long as *Use the spool's price when it is known* is on. The spool is the one in the slot the
  printer proposes for that filament, or the printer's only slot; when AMPI cannot tell, the price list applies.
- The AI assistant can name the cost of a checked file too.
