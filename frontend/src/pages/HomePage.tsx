import './home.css'

/** The front door: which game are you here for. Public, so it holds no player photos and nothing about a league. */
export function HomePage() {
  return (
    <main className="fd">
      <a className="fd-side fd-afl" href="/afl">
        <span className="fd-ground" aria-hidden="true">
          <svg viewBox="0 0 1000 760" preserveAspectRatio="xMidYMid meet">
            <defs><clipPath id="fd-oval"><ellipse cx="500" cy="380" rx="480" ry="360" /></clipPath></defs>
            <g clipPath="url(#fd-oval)">
              <rect width="1000" height="760" fill="#2c7a3a" />
              {Array.from({ length: 10 }, (_, i) => <rect key={i} x={i * 100} width="50" height="760" fill="#348a44" />)}
            </g>
            <g fill="none" stroke="#fff" strokeWidth="5">
              <ellipse cx="500" cy="380" rx="466" ry="346" />
              <rect x="365" y="245" width="270" height="270" />
              <circle cx="500" cy="380" r="18" /><circle cx="500" cy="380" r="54" /><path d="M500 326v108" />
              <path d="M34 347h54v66H34M966 347h-54v66h54" />
              <path d="M150 135a285 285 0 0 1 0 490M850 135a285 285 0 0 0 0 490" />
            </g>
          </svg>
        </span>
        <span className="fd-words"><img src="/static/icons/kl-logo.webp" alt="" className="fd-kl" /><strong>AFL</strong><b>Keeper League</b></span>
      </a>
      <a className="fd-side fd-epl" href="/epl/">
        <span className="fd-ground" aria-hidden="true">
          <svg viewBox="0 0 1000 700" preserveAspectRatio="xMidYMid meet">
            <rect width="1000" height="700" fill="#1f8a3f" />
            {Array.from({ length: 10 }, (_, i) => <rect key={i} x={i * 100} width="50" height="700" fill="#279a4a" />)}
            <g fill="none" stroke="#fff" strokeWidth="5">
              <rect x="30" y="30" width="940" height="640" /><path d="M500 30v640" /><circle cx="500" cy="350" r="86" />
              <rect x="30" y="160" width="152" height="380" /><rect x="30" y="265" width="52" height="170" /><path d="M182 283a86 86 0 0 1 0 134" />
              <rect x="818" y="160" width="152" height="380" /><rect x="918" y="265" width="52" height="170" /><path d="M818 283a86 86 0 0 0 0 134" />
              <path d="M30 48a18 18 0 0 0 18-18M952 30a18 18 0 0 0 18 18M30 652a18 18 0 0 1 18 18M952 670a18 18 0 0 1 18-18" />
            </g>
            <circle cx="500" cy="350" r="7" fill="#fff" /><circle cx="134" cy="350" r="6" fill="#fff" /><circle cx="866" cy="350" r="6" fill="#fff" />
          </svg>
        </span>
        <span className="fd-words"><img src="/epl/img/pl/pl-icon-white.svg" alt="" className="fd-lion" /><strong>EPL</strong><b>EDL</b></span>
      </a>
    </main>
  )
}
