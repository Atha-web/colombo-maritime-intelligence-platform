import Link from "next/link";

export default function NotFound() {
  return (
    <div className="card stack">
      <h1>Page not found</h1>
      <p>That page does not exist.</p>
      <p><Link href="/">← Back to the dashboard</Link></p>
    </div>
  );
}
