import { defineConfig } from 'vite'
import react from '@vitejs/plugin-react'

export default defineConfig({
  plugins: [react()],
  server: {
    // Step 5-4: LAN内の他デバイス（スマホ等）からアクセスできるよう全インターフェースで待受
    // （`--host` 相当）。/api・/ws は同一Vite経由でバックエンド(localhost:8000)へプロキシされる。
    host: true,
    port: 5173,
    proxy: {
      '/api': 'http://localhost:8000',
      '/ws': {
        target: 'ws://localhost:8000',
        ws: true,
      },
    },
  },
})
