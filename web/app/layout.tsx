import type { Metadata, Viewport } from "next";
import { FeedBanner, Footer, Header } from "@/components/SiteChrome";
import "./globals.css";

export const metadata: Metadata = {
  title: { default: "Colombo Maritime Intelligence", template: "%s · Colombo Maritime Intelligence" },
  description:
    "Search commercial vessels by name, IMO or MMSI, track their position, and see predicted arrival, berthing and departure times for the Port of Colombo.",
};

export const viewport: Viewport = { width: "device-width", initialScale: 1, themeColor: "#0b3b5c" };

export default function RootLayout({ children }: { children: React.ReactNode }) {
  return (
    <html lang="en">
      <body>
        <a className="skip-link" href="#main">Skip to content</a>
        <FeedBanner />
        <Header />
        <main id="main">{children}</main>
        <Footer />
      </body>
    </html>
  );
}
