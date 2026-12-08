/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** `operational` reads the local API only; anything else (default) shows the marked mock-ups. */
  readonly VITE_DATA_MODE?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
