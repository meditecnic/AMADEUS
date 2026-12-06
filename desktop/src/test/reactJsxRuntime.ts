import { jsx } from 'react/jsx-runtime';

export { Fragment, jsxs } from 'react/jsx-runtime';

// Vite's development JSX transform passes a fourth isStaticChildren argument; the production runtime
// does not need it. Keeping this adapter local to Vitest leaves the application build untouched.
export const jsxDEV: typeof jsx = (type, config, key) => jsx(type, config, key);
