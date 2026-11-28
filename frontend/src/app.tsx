import { IdentityForm } from "./components/identity-form";
import { ReviewQueue } from "./components/review-queue";
import { identityKey, useIdentity } from "./hooks/use-identity";

export function App() {
  const [identity, setIdentity] = useIdentity();

  return (
    <div className="page">
      <header className="page-header">
        <h1>Review queue</h1>
        <IdentityForm identity={identity} onChange={setIdentity} />
      </header>
      <main>
        {identity ? (
          <ReviewQueue key={identityKey(identity)} identity={identity} />
        ) : (
          <p className="queue-state">
            Enter a workspace admin to see the media held for review in that workspace.
          </p>
        )}
      </main>
    </div>
  );
}
