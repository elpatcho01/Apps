# RPI fares and other travel: nowcast

Month-on-month change in CHBR. Last published month: **Aug 2026** (index 690.8).

Inputs: export generated 2026-12-18T11:22:33.965851+00:00; panel to 2026-12-17; mm23 from the export; mm23 to 2026-08; hand-supplied none; index-day overrides none

| Month | Index day | Statistical | Scraping (basket seen) | Policy | **Forecast** | 80% range | Backtest ±2pp / ±5pp | Level | y/y |
|---|---|---|---|---|---|---|---|---|---|
| Sep 2026 | 15 Sep | -18.3 | +0.0 (0%) | — | **-18.3%** | -22.1 to -14.5 | 5/14 · 13/14 | 564.2 | -6.5% |
| Oct 2026 | 13 Oct | +0.9 | +0.3 (29%) | — | **+1.2%** | -1.1 to +3.5 | 10/14 · 14/14 | 571.1 | -6.2% |
| Nov 2026 | 10 Nov | -10.3 | +0.8 (29%) | — | **-9.5%** | -11.7 to -7.2 | 11/14 · 14/14 | 516.9 | -4.9% |
| Dec 2026 | 15 Dec | +28.6 | -3.4 (29%) | — | **+25.2%** | +20.9 to +29.4 | 8/14 · 12/14 | 646.9 | +4.8% |
| Jan 2027 | 12 Jan | -20.1 | +0.0 (0%) | -1.3 | **-21.4%** | -25.2 to -17.7 | 8/15 · 15/15 | 508.2 | -3.3% |
| Feb 2027 | 09 Feb | +3.6 | -1.9 (46%) | — | **+1.7%** | +0.8 to +2.5 | 15/15 · 15/15 | 516.6 | -6.2% |

## How each month was built

- **Sep 2026** — air fares -28.8% (median of 2025, 2024, 2023) × sensitivity 0.562 + non-air -2.1pp (median of 2025, 2024, 2023) = -18.3%.
  - scraping: no cell priced on both index days of this step
- **Oct 2026** — median RPI move of 2025, 2024, 2023 = +0.9% (copying RPI moves beat the air route in this month's backtest).
  - scraped domestic 1m: -23.0% against a norm of -15.8% (weight 0.029, days 5/4)
  - scraped european 1m: +3.8% against a norm of -2.4% (weight 0.207, days 5/4)
  - scraped long_haul 1m: +9.9% against a norm of +7.2% (weight 0.056, days 5/4)
- **Nov 2026** — air fares -19.3% (median of 2025, 2024, 2023) × sensitivity 0.537 + non-air +0.1pp (median of 2025, 2024, 2023) = -10.3%.
  - scraped domestic 1m: -0.7% against a norm of -12.5% (weight 0.029, days 4/9)
  - scraped european 1m: -9.1% against a norm of -25.2% (weight 0.207, days 4/9)
  - scraped long_haul 1m: -16.5% against a norm of -4.3% (weight 0.056, days 4/9)
- **Dec 2026** — air fares +57.1% (median of 2023, 2022, 2017) × sensitivity 0.537 + non-air -2.0pp (median of 2025, 2024, 2023) = +28.6%.
  - scraped domestic 1m: +13.3% against a norm of -0.8% (weight 0.029, days 9/8)
  - scraped european 1m: +19.7% against a norm of +92.0% (weight 0.207, days 9/8)
  - scraped long_haul 1m: +90.2% against a norm of +59.3% (weight 0.056, days 9/8)
- **Jan 2027** — air fares -38.9% (median of 2024, 2023, 2018) × sensitivity 0.537 + non-air +0.7pp (median of 2026, 2025, 2024) = -20.1%.
  - scraping: no cell priced on both index days of this step
  - policy -1.3pp: GBP2 single bus fare cap in England from 1 January 2027, down from GBP3: bus index about -7% x bus share of the group about 0.18. Precedents: January 2023 (GBP2 cap introduced) bus -19.3% against a normal ~-6%; January 2025 (cap raised to GBP3) bus +0.9%. Source: DfT announcement of 22 July 2026, via secondary coverage (gov.uk not reached).
- **Feb 2027** — air fares +6.5% (median of 2026, 2025, 2024) × sensitivity 0.537 + non-air +0.1pp (median of 2026, 2025, 2024) = +3.6%.
  - scraped european 3m: -21.6% against a norm of +13.8% (weight 0.207, days 9/6)
  - scraped long_haul 3m: +0.5% against a norm of -0.4% (weight 0.251, days 9/6)

## Backtest, 2010 onwards (each year forecast from earlier years only)

| Month | Route used | Years | Typical error | Bias | Within ±2pp | Within ±5pp | Air route | Copying RPI moves |
|---|---|---|---|---|---|---|---|---|
| Sep | air | 14 | 2.95pp | -1.00pp | 5/14 | 13/14 | 2.95pp | 3.70pp |
| Oct | copy | 14 | 1.80pp | +0.04pp | 10/14 | 14/14 | 1.93pp | 1.80pp |
| Nov | air | 14 | 1.76pp | -0.50pp | 11/14 | 14/14 | 1.76pp | 2.11pp |
| Dec | air | 14 | 3.32pp | +0.69pp | 8/14 | 12/14 | 3.32pp | 5.86pp |
| Jan | air | 15 | 2.87pp | -1.37pp | 8/15 | 15/15 | 2.87pp | 5.29pp |
| Feb | air | 15 | 0.66pp | +0.11pp | 15/15 | 15/15 | 0.66pp | 0.73pp |

## Scraping record

Reliability applied: **0.50** — prior (0 of 6 months scored).

No published month yet has scraped prices on both of its index days.
