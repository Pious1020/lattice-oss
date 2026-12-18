import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'
import tailwindcss from '@tailwindcss/vite'

export default defineConfig({
  plugins: [react(), tailwindcss()],
  build: {
    rollupOptions: {
      output: {
        manualChunks: {
          // three + R3F/drei are the bulk of the bundle — split them out so
          // the app shell stays small and the 3D stack caches independently.
          three: ['three', '@react-three/fiber', '@react-three/drei'],
          motion: ['gsap', 'lenis'],
        },
      },
    },
    // The three.js chunk is inherently ~1MB minified; the warning adds noise
    // without an actionable fix beyond what manualChunks already does.
    chunkSizeWarningLimit: 1100,
  },
})
