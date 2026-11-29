import type { Metadata } from "next";
import { SessionProvider, TopBar } from "@/components/Session";
import "./globals.css";

export const metadata: Metadata = {
  title: "SVAGA",
  description: "Self-Verifying Agent-Generated Applications",
};

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <a href="#main" className="skip">
          Skip to content
        </a>
        <SessionProvider>
          <TopBar />
          <main id="main" className="page">
            {children}
          </main>
        </SessionProvider>
      </body>
    </html>
  );
}
