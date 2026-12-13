import { act } from 'react';

// Fail loudly, once, if React was loaded without its test helpers instead of
// letting every rendering test die with "act is not a function".
if (typeof act !== 'function') {
  throw new Error(
    'React loaded its production build, so act() is missing. Run the tests with NODE_ENV=test.',
  );
}
