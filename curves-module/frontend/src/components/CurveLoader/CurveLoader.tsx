import type { ReactElement } from 'react'

type CurveLoaderProps = { title: string; note?: string; overlay?: boolean }

/** Centered loading state: a yield curve that draws itself, with a short status line. */
export function CurveLoader({ title, note, overlay = false }: CurveLoaderProps): ReactElement {
  return (
    <div className={`curve-loader${overlay ? ' curve-loader--overlay' : ''}`} role="status" aria-live="polite">
      <svg className="curve-loader__icon" viewBox="0 0 120 64" aria-hidden="true">
        <path className="curve-loader__grid" d="M8 56H112M8 38H112M8 20H112" />
        <path className="curve-loader__track" d="M8 44C24 50 34 52 46 46S70 26 84 22 104 18 112 16" />
        <path className="curve-loader__line" pathLength="100" d="M8 44C24 50 34 52 46 46S70 26 84 22 104 18 112 16" />
        <path className="curve-loader__line curve-loader__line--stress" pathLength="100" d="M8 30C24 36 34 38 46 32S70 14 84 10 104 7 112 6" />
      </svg>
      <p className="curve-loader__title">{title}</p>
      {note && <p className="curve-loader__note">{note}</p>}
    </div>
  )
}
