import { defineConfig } from "astro/config";
import node from "@astrojs/node";
import tailwindcss from "@tailwindcss/vite";

export default defineConfig({
  output: "server",
  adapter: node({ mode: "standalone" }),
  server: { port: 4322, host: "127.0.0.1" },
  vite: { plugins: [tailwindcss()] },
  security: { checkOrigin: false },
});
