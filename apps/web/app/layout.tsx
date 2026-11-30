import type { Metadata } from 'next'
import './styles.css'
import './live.css'

export const metadata: Metadata = {
  title: 'AutoLingua · 翻译工作台与知识库',
  description: '汽车说明书多语言翻译与知识库',
  icons: { icon: '/favicon.svg' },
}

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return <html lang="zh-CN"><body className="min-h-screen bg-white text-zinc-950 antialiased"><div id="root">{children}</div></body></html>
}
