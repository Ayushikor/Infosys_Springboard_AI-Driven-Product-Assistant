import { defineConfig } from 'vite';
import react from '@vitejs/plugin-react';

export default defineConfig({
  plugins: [react()],

  // Pre-bundle common dependencies for a faster and more stable dev startup.
  optimizeDeps: {
    include: [
      'react',
      'react-dom',
      'react-router-dom',
      'axios',
      'lucide-react',
    ],
  },

  build: {
    // Keep individual feature pages lazy-loaded in App.jsx.
    rollupOptions: {
      output: {
        manualChunks(id) {
          if (!id.includes('node_modules')) return;

          if (id.includes('/react/') || id.includes('/react-dom/')) {
            return 'react-vendor';
          }

          if (id.includes('/react-router/')) {
            return 'router-vendor';
          }

          if (id.includes('/recharts/') || id.includes('/d3-')) {
            return 'charts-vendor';
          }

          if (id.includes('/lucide-react/')) {
            return 'icons-vendor';
          }

          if (id.includes('/axios/')) {
            return 'http-vendor';
          }
        },
      },
    },
  },
});
