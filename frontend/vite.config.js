import { defineConfig, loadEnv } from "vite";
import react from "@vitejs/plugin-react";
import tailwindcss from "@tailwindcss/vite";

// Production-only Content-Security-Policy. It is built from VITE_API_URL, so the browser may
// talk to your API and nowhere else; scripts can only come from this site.
function contentSecurityPolicy(apiUrl) {
  let apiOrigin = "http://localhost:8000";
  try {
    apiOrigin = new URL(apiUrl).origin;
  } catch {
    /* keep the default */
  }
  return [
    "default-src 'self'",
    "script-src 'self'",
    "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com",
    "font-src 'self' https://fonts.gstatic.com",
    "img-src 'self' data:",
    `connect-src 'self' ${apiOrigin}`,
    "object-src 'none'",
    "base-uri 'self'",
    "form-action 'self'",
  ].join("; ");
}

export default defineConfig(({ mode }) => {
  const env = loadEnv(mode, process.cwd(), "");
  const apiUrl = process.env.VITE_API_URL || env.VITE_API_URL || "http://localhost:8000";
  return {
    plugins: [
      react(),
      tailwindcss(),
      {
        name: "inject-content-security-policy",
        apply: "build",
        transformIndexHtml() {
          return [
            {
              tag: "meta",
              attrs: { "http-equiv": "Content-Security-Policy", content: contentSecurityPolicy(apiUrl) },
              injectTo: "head-prepend",
            },
          ];
        },
      },
    ],
    server: { port: 5173, host: true },
  };
});