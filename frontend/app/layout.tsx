import type { Metadata, Viewport } from "next";
import { Noto_Sans_JP } from "next/font/google";

const notoSansJp = Noto_Sans_JP({ subsets: ["latin"], weight: ["400", "500", "700", "800"], display: "swap" });
import "./globals.css";
import Header from "./header";
import Background from "./background";
import { PreferencesProvider } from "./i18n";
import { AuthProvider } from "./auth";

export const metadata: Metadata = {
  title: "study-agent-ai",
  description: "Manage deadlines and study plan",
  manifest: "/manifest.webmanifest",
};

export const viewport: Viewport = {
  themeColor: "#137a7f",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en" suppressHydrationWarning>
      <body className={notoSansJp.className}>
        <PreferencesProvider>
          <AuthProvider>
            <Background />
            <Header />
            {children}
          </AuthProvider>
        </PreferencesProvider>
      </body>
    </html>
  );
}
