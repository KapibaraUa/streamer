interface Props {
  title: string;
  stage: number;
}

/** Экран, который появится на указанном этапе плана реализации. */
export default function Placeholder({ title, stage }: Props) {
  return (
    <section>
      <h1>{title}</h1>
      <p style={{ color: "var(--muted)" }}>Появится на этапе {stage}.</p>
    </section>
  );
}
