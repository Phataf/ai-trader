/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** `operational` reads the local API only; anything else (default) shows the marked mock-ups. */
  readonly VITE_DATA_MODE?: string;
  /** API named by an operational build: `owner` (8765) or `simulation` (8766), set by `vite.config.ts`. */
  readonly VITE_API_TARGET?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
