import { useRef, useState, type CSSProperties, type PointerEvent } from 'react';

/** Wychylenie gałki: x w prawo, y w górę, każde w [-1, 1] (koło, nie kwadrat). */
export type Stick = { x: number; y: number };

const DEADZONE = 0.12;

/** Kółko do sterowania palcem (działa też myszą). Puszczenie wraca gałkę na środek = stop. */
export function Joystick({ onChange, disabled }: { onChange: (stick: Stick) => void; disabled?: boolean }) {
  const base = useRef<HTMLDivElement>(null);
  const pointer = useRef<number | null>(null);
  const [knob, setKnob] = useState<Stick>({ x: 0, y: 0 });
  const [active, setActive] = useState(false);

  function update(e: PointerEvent) {
    const rect = base.current!.getBoundingClientRect();
    const r = rect.width / 2;
    let x = (e.clientX - rect.left - r) / r;
    let y = -(e.clientY - rect.top - r) / r;
    const len = Math.hypot(x, y);
    if (len > 1) {
      x /= len;
      y /= len;
    }
    setKnob({ x, y });
    // Martwa strefa przeskalowana tak, żeby za nią wychylenie rosło płynnie od zera.
    const mag = Math.min(1, len);
    const scaled = mag < DEADZONE ? 0 : (mag - DEADZONE) / (1 - DEADZONE);
    const k = mag > 0 ? scaled / mag : 0;
    onChange({ x: x * k, y: y * k });
  }

  function release(e: PointerEvent) {
    if (pointer.current !== e.pointerId) return;
    pointer.current = null;
    setActive(false);
    setKnob({ x: 0, y: 0 });
    onChange({ x: 0, y: 0 });
  }

  return (
    <div
      ref={base}
      className={`joy ${disabled ? 'joy-off' : ''} ${active ? 'joy-on' : ''}`}
      role="application"
      aria-label="Joystick: góra/dół = przód/tył, lewo/prawo = obrót"
      onPointerDown={(e) => {
        if (disabled || pointer.current !== null) return;
        pointer.current = e.pointerId;
        setActive(true);
        try {
          e.currentTarget.setPointerCapture(e.pointerId); // palec może wyjechać poza kółko
        } catch {
          // wskaźnik już nieaktywny — sterowanie i tak działa w obrębie kółka
        }
        update(e);
      }}
      onPointerMove={(e) => {
        if (pointer.current === e.pointerId) update(e);
      }}
      onPointerUp={release}
      onPointerCancel={release}
      onLostPointerCapture={release}
    >
      <span className="joy-arrow joy-up" aria-hidden="true" />
      <span className="joy-arrow joy-down" aria-hidden="true" />
      <span className="joy-arrow joy-left" aria-hidden="true" />
      <span className="joy-arrow joy-right" aria-hidden="true" />
      <span className="joy-knob" style={{ '--jx': knob.x, '--jy': -knob.y } as CSSProperties} />
    </div>
  );
}
