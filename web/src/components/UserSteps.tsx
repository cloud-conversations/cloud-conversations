/** The commands the user runs after the build, under a heading. */
export function UserSteps({ steps }: { steps: string[] }) {
  return (
    <div>
      <p className="text-xs font-semibold text-grey uppercase tracking-wide mb-1">
        After the build, run these yourself
      </p>
      <ol className="list-decimal pl-5 text-sm">
        {steps.map((step) => (
          <li key={step} className="font-mono">
            {step}
          </li>
        ))}
      </ol>
    </div>
  );
}
