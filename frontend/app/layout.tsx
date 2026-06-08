import type { ReactNode } from "react";

export const metadata = {
  title: "Auto-Capture CRM",
  description: "A CRM that writes itself.",
};

export default function RootLayout({ children }: { children: ReactNode }) {
  return (
    <html lang="en">
      <body
        style={{
          fontFamily: "system-ui, -apple-system, sans-serif",
          margin: 0,
          padding: "2rem",
          background: "#0b0c0f",
          color: "#e8e8ea",
        }}
      >
        {children}
      </body>
    </html>
  );
}
