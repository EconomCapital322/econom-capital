import type { ScenarioParameters } from './curveTypes'

export const STANDARD_PARAMETERS: Readonly<ScenarioParameters> = {
  p: 4,
  k: 5,
  d: 3,
}

export const PARAMETER_FIELDS = [
  { key: 'p', name: 'Параллельный шок', symbol: 'P' },
  { key: 'k', name: 'Краткосрочный шок', symbol: 'K' },
  { key: 'd', name: 'Долгосрочный шок', symbol: 'D' },
] as const

export const MAX_SCENARIO_PARAMETER = 50
export const PARAMETER_ERROR = 'Введите число больше 0 и не больше 50 п. п.'

export function isPositiveParameter(value: number): boolean {
  return Number.isFinite(value) && value > 0 && value <= MAX_SCENARIO_PARAMETER
}

const rateFormat = new Intl.NumberFormat('ru-RU', { minimumFractionDigits: 2, maximumFractionDigits: 2 })

export function formatRate(value: number): string {
  return rateFormat.format(value)
}

/** Preserve the selected number, including tiny positive shocks. Rate labels
 * have their own deliberate two-decimal rounding and remain unchanged.
 */
export function formatParameter(value: number): string {
  return String(value).replace('.', ',')
}
