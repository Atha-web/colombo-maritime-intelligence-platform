import type { Metadata } from "next";
import "./globals.css";

export const metadata: Metadata = {
  title: "Colombo Maritime Intelligence",
  description: "Public vessel discovery, AIS tracking and Colombo port arrival intelligence.",
};

export default function RootLayout({ children }: Readonly<{ children: React.ReactNode }>) {
  return <html lang="en"><body>{children}</body></html>;
}
