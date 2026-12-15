export interface AuthDiagnosticState {
  firebaseUserExists: boolean;
  authInitializationComplete: boolean;
}

let getter: (() => AuthDiagnosticState) | null = null;

export function registerAuthDiagnosticStateGetter(fn: () => AuthDiagnosticState) {
  getter = fn;
}

export function getAuthDiagnosticState(): AuthDiagnosticState {
  if (!getter) {
    return { firebaseUserExists: false, authInitializationComplete: false };
  }
  return getter();
}
