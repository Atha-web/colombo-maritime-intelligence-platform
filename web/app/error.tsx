"use client";

export default function ErrorPage({ reset }: { error: Error & { digest?: string }; reset: () => void }) {
  return (
    <div className="card stack" role="alert">
      <h1>Something went wrong</h1>
      <p>The page could not be displayed. Please try again.</p>
      <p><button onClick={reset}>Try again</button></p>
    </div>
  );
}
