# SPDX-License-Identifier: Apache-2.0


class NautraError(Exception):
    """Why a run has no exit code of its program's."""


class BinaryNotFound(NautraError):
    """There is no nautra to run."""


class RunRefused(NautraError):
    """Nautra refused the run or could not start it. The message is nautra's."""


class Terminated(NautraError):
    """The run was ended by :meth:`Process.terminate`."""
