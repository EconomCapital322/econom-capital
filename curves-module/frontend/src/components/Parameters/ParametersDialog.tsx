import { useEffect, useId, useRef, useState } from 'react'
import { createPortal } from 'react-dom'
import type { FormEvent, ReactPortal } from 'react'
import type { ScenarioParameters } from '../../utils/curveTypes'
import { isPositiveParameter, PARAMETER_FIELDS, MAX_SCENARIO_PARAMETER, PARAMETER_ERROR, STANDARD_PARAMETERS } from '../../utils/parameters'
import { Button } from '../ui/Button'

export interface ParametersDialogProps {
  initialValue: ScenarioParameters
  onApply: (value: ScenarioParameters) => void
  onClose: () => void
  initialErrors?: Partial<Record<keyof ScenarioParameters, string>>
  portalTarget?: ShadowRoot
}

type Draft = Record<keyof ScenarioParameters, string>

function toDraft(value: Readonly<ScenarioParameters>): Draft {
  return { p: String(value.p), k: String(value.k), d: String(value.d) }
}

export function ParametersDialog({ initialValue, onApply, onClose, initialErrors, portalTarget }: ParametersDialogProps): ReactPortal {
  const [draft, setDraft] = useState(() => toDraft(initialValue))
  const [edited, setEdited] = useState<Record<keyof ScenarioParameters, boolean>>(() => ({
    p: initialValue.p !== STANDARD_PARAMETERS.p,
    k: initialValue.k !== STANDARD_PARAMETERS.k,
    d: initialValue.d !== STANDARD_PARAMETERS.d,
  }))
  const [errors, setErrors] = useState<Partial<Record<keyof ScenarioParameters, string>>>(initialErrors ?? {})
  const [closing, setClosing] = useState(false)
  const dialogRef = useRef<HTMLDivElement | null>(null)
  const backdropRef = useRef<HTMLDivElement | null>(null)
  const firstInputRef = useRef<HTMLInputElement | null>(null)
  const titleId = useId()
  const descriptionId = useId()

  useEffect(() => {
    const previousOverflow = document.body.style.overflow
    document.body.style.overflow = 'hidden'
    firstInputRef.current?.focus({ preventScroll: true })
    function handleKeyDown(event: KeyboardEvent) {
      if (event.key === 'Escape') { event.preventDefault(); setClosing(true); return }
      if (event.key !== 'Tab') return
      const focusable = dialogRef.current?.querySelectorAll<HTMLElement>('button:not(:disabled), input:not(:disabled)')
      if (!focusable?.length) return
      const first = focusable[0]
      const last = focusable[focusable.length - 1]
      const active = portalTarget?.activeElement ?? document.activeElement
      if (event.shiftKey && active === first) { event.preventDefault(); last.focus() }
      else if (!event.shiftKey && active === last) { event.preventDefault(); first.focus() }
    }
    document.addEventListener('keydown', handleKeyDown)
    return () => { document.body.style.overflow = previousOverflow; document.removeEventListener('keydown', handleKeyDown) }
  }, [portalTarget])

  useEffect(() => {
    if (!closing) return
    let active = true
    const animations = [dialogRef.current, backdropRef.current].flatMap(element => element?.getAnimations() ?? [])
    void Promise.allSettled(animations.map(animation => animation.finished)).then(() => {
      if (active) onClose()
    })
    return () => { active = false }
  }, [closing, onClose])

  function adjust(key: keyof ScenarioParameters, delta: number) {
    const current = Number(draft[key])
    if (!Number.isFinite(current)) return
    const next = current + delta
    if (!Number.isFinite(next)) return
    // These controls add/subtract one point; manual entry still accepts any
    // positive fraction (step="any"). They do not impose a minimum or round.
    setEdited(previous => ({ ...previous, [key]: true }))
    setDraft(previous => ({ ...previous, [key]: String(next) }))
    setErrors(previous => ({ ...previous, [key]: undefined }))
  }

  function submit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (closing) return
    const next = { p: Number(draft.p), k: Number(draft.k), d: Number(draft.d) }
    const nextErrors: typeof errors = {}
    for (const { key } of PARAMETER_FIELDS) {
      if (draft[key].trim() === '' || !isPositiveParameter(next[key])) nextErrors[key] = PARAMETER_ERROR
    }
    setErrors(nextErrors)
    if (Object.keys(nextErrors).length) {
      const key = PARAMETER_FIELDS.find(({ key }) => nextErrors[key])?.key
      if (key) dialogRef.current?.querySelector<HTMLInputElement>(`[name="${key}"]`)?.focus()
      return
    }
    onApply(next)
    setClosing(true)
  }

  return createPortal(
    <>
      <div ref={backdropRef} className="modal-backdrop show parameters-backdrop" data-closing={closing ? '' : undefined} />
      <div className="modal d-block parameters-modal" data-closing={closing ? '' : undefined} role="dialog" aria-modal="true" aria-labelledby={titleId} aria-describedby={descriptionId} onMouseDown={(event) => { if (event.target === event.currentTarget) setClosing(true) }}>
        <div className="modal-dialog modal-dialog-centered">
          <div className="modal-content" ref={dialogRef}>
            <div className="modal-header">
              <h2 id={titleId} className="modal-title">Смена параметров сценариев</h2>
              <button className="dialog-close" type="button" aria-label="Закрыть" onClick={() => setClosing(true)}>
                <svg width="16" height="16" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="1.6" strokeLinecap="round" aria-hidden="true">
                  <path d="m6 6 12 12M18 6 6 18" />
                </svg>
              </button>
            </div>
            <form onSubmit={submit} noValidate>
              <div className="modal-body">
                <p id={descriptionId} className="dialog-description">Задайте величину шоков в процентных пунктах</p>
                {PARAMETER_FIELDS.map(({ key, name, symbol }, i) => (
                  <div className="parameter-field" key={key}>
                    <label className="form-label" htmlFor={`${titleId}-${key}`}><span>{name} ({symbol})</span></label>
                    <div className={`input-group parameter-input ${edited[key] ? 'parameter-input--edited' : ''} ${errors[key] ? 'parameter-input--invalid' : ''}`}>
                      <input ref={i === 0 ? firstInputRef : undefined} className={`form-control ${errors[key] ? 'is-invalid' : ''}`} id={`${titleId}-${key}`} name={key} type="number" step="any" max={MAX_SCENARIO_PARAMETER} inputMode="decimal" style={{ width: `${Math.max(draft[key].length, 1)}ch` }} value={draft[key]} aria-invalid={!!errors[key]} aria-describedby={errors[key] ? `${titleId}-${key}-error` : undefined} onChange={(event) => { setEdited(prev => ({ ...prev, [key]: true })); setDraft((prev) => ({ ...prev, [key]: event.target.value })); setErrors((prev) => ({ ...prev, [key]: undefined })) }} />
                      <span className="input-group-text">п. п.</span>
                      <span className="parameter-stepper">
                        <button type="button" aria-label={`Увеличить ${symbol}`} onClick={() => adjust(key, 1)}><svg viewBox="0 0 16 9" aria-hidden="true"><path d="m1 8 7-7 7 7" /></svg></button>
                        <button type="button" aria-label={`Уменьшить ${symbol}`} onClick={() => adjust(key, -1)}><svg viewBox="0 0 16 9" aria-hidden="true"><path d="m1 1 7 7 7-7" /></svg></button>
                      </span>
                    </div>
                    {errors[key] && <p className="parameter-error" id={`${titleId}-${key}-error`} role="alert">{errors[key]}</p>}
                  </div>
                ))}

              </div>
              <div className="modal-footer"><Button variant="outline" onClick={() => setClosing(true)}>Отмена</Button><Button type="submit">Применить</Button></div>
            </form>
          </div>
        </div>
      </div>
    </>, portalTarget ?? document.body,
  )
}
