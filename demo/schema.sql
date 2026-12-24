CREATE TABLE orders (
    id uuid PRIMARY KEY DEFAULT uuidv7(),
    amount_cents integer NOT NULL CHECK (amount_cents > 0),
    status text NOT NULL DEFAULT 'pending' CHECK (status IN ('pending', 'paid', 'failed')),
    created_at timestamptz NOT NULL DEFAULT now()
);

CREATE TABLE deploys (
    id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    service text NOT NULL CHECK (service IN ('checkout', 'payments')),
    version text NOT NULL CHECK (version <> ''),
    deployed_at timestamptz NOT NULL DEFAULT now()
);
