from multiprocessing import get_context

from backend.core.process_check import DocumentAnalyzer, analyze_check
from backend.domain.check import Check


def analyze_in_child(connection, analyzer: DocumentAnalyzer, check: Check) -> None:
    with connection:
        connection.send(analyze_check(analyzer, check))


def run_with_deadline(analyzer: DocumentAnalyzer, check: Check, seconds: int) -> Check:
    context = get_context("spawn")
    receiver, sender = context.Pipe(duplex=False)
    process = context.Process(target=analyze_in_child, args=(sender, analyzer, check))
    with receiver, sender:
        process.start()
        sender.close()
        try:
            if receiver.poll(seconds):
                return receiver.recv()
        except EOFError:
            pass
        finally:
            process.join(timeout=1)
            if process.is_alive():
                process.kill()
                process.join()
            process.close()
    return check.finish(None)
