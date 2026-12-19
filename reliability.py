"""Apply checked AirSane 0.4.16 scan lifecycle patches."""
from pathlib import Path


def replace(path, changes):
    p = Path(path)
    source = p.read_text()
    for old, new in changes:
        if source.count(old) != 1:
            raise ValueError(f"{path}: expected exactly one {old!r}")
        source = source.replace(old, new)
    p.write_text(source)


replace("web/httpserver.cpp", [
    ("              if (fd >= 0)\n                std::thread", """#ifdef SO_NOSIGPIPE
              // Ignore disconnected HTTP clients even if a dependency resets SIGPIPE.
              if (fd >= 0) {
                const int enabled = 1;
                if (::setsockopt(fd, SOL_SOCKET, SO_NOSIGPIPE,
                                 &enabled, sizeof(enabled)) != 0) {
                  ::close(fd);
                  fd = -1;
                }
              }
#endif
              if (fd >= 0)
                std::thread"""),
])
replace("server/scanner.cpp", [
    ("""  std::lock_guard<std::mutex> lock(p->mJobsMutex);
  auto i = p->mJobs.find(uuid);
  if (i == p->mJobs.end())
    return false;
  i->second->cancel();""", """  const auto job = getJob(uuid);
  if (!job)
    return false;
  job->cancel();"""),
])
replace("server/scanjob.cpp", [
    ("#include <atomic>", """#include <atomic>
#include <mutex>
#ifdef __APPLE__
#include <os/log.h>
#endif
static void logScanDiagnostic(const char* code) {
#ifdef __APPLE__
  static const auto logger = os_log_create("local.canon.mb5000.airscan", "scan-diagnostics");
  os_log_error(logger, "%{public}s", code);
#else
  (void)code;
#endif
}"""),
    ("  WorkerThread mWorkerThread;", """  // Serialize submitters even when the worker finishes before the first wakes.
  std::mutex mDispatchMutex;
  std::atomic<bool> mCancelRequested{false};
  WorkerThread mWorkerThread;
  void dispatch(WorkerThread::Callable& call) {
    std::lock_guard<std::mutex> lock(mDispatchMutex);
    mWorkerThread.executeSynchronously(call);
  }"""),
    ("  p->mWorkerThread.executeSynchronously(functionCall);\n  return functionCall.result;", "  p->dispatch(functionCall);\n  return functionCall.result;"),
    ("  p->mWorkerThread.executeSynchronously(functionCall);\n  return *this;", "  p->dispatch(functionCall);\n  return *this;"),
    ("""  if (!mpSession) {
    ok = (openSession() == SANE_STATUS_GOOD);
    if (ok)
      mpSession->dump_options();
  }
  startSession();""", """  if (!mpSession) {
    const auto status = openSession();
    if (status != SANE_STATUS_GOOD) {
      updateStatus(status);
      closeSession();
      return false;
    }
    mpSession->dump_options();
  }
  if (!isProcessing())
    return false;
  startSession();"""),
    ("""  if (pEncoder)
      pEncoder->endDocument();
  mLastActive""", """  if (pEncoder)
      pEncoder->endDocument();
  const bool canceledByClient =
      mState == canceled || (mCancelRequested && mState != completed);
  if (!os || canceledByClient) {
    mState = canceledByClient ? canceled : aborted;
    mStateReason = canceledByClient ? PWG_JOB_CANCELED_BY_USER : PWG_ERRORS_DETECTED;
    closeSession();
  }
  mLastActive"""),
    ("""  p->mState = canceled;
  p->mStateReason = PWG_JOB_CANCELED_BY_USER;
  p->closeSession();""", """  // AirScan clients DELETE completed jobs as cleanup; keep their final result.
  if (p->isFinished())
    return *this;
  if (!p->mCancelRequested.exchange(true))
    logScanDiagnostic("MB5000_SCAN_CANCELED");
  struct : WorkerThread::Callable {
    Private* job = nullptr;
    void onCall() override {
      // Only active jobs got here. Real completion wins, but a stream
      // error racing with this active cancellation should not change it
      // into an apparent scanner failure.
      if (job->mState == completed)
        return;
      job->mState = canceled;
      job->mStateReason = PWG_JOB_CANCELED_BY_USER;
      job->closeSession();
    }
  } call;
  call.job = p;
  p->dispatch(call);"""),
    ("  return mState == processing;", "  return !mCancelRequested && mState == processing;"),
    ("  if(!atomicTransition(pending, processing))", "  if(mCancelRequested || !atomicTransition(pending, processing))"),
    ("""    if (mIntent == "Photo")
      mColorMode = mpScanner->colorScanModeName();
    else
      mColorMode = mpScanner->grayScanModeName();""", """    mColorScan = (mIntent == "Photo");
    mColorMode = mColorScan ? mpScanner->colorScanModeName() : mpScanner->grayScanModeName();"""),
])

replace("server/scanjob.cpp", [
    ("  ok = isProcessing();\n  if (!ok)", """  ok = isProcessing();
  if (ok) {
    const auto params = mpSession->parameters();
    if (!params || params->pixels_per_line <= 0 || params->lines <= 0 ||
        params->bytes_per_line <= 0) {
      std::cerr << "Scan backend returned invalid image geometry" << std::endl;
      updateStatus(SANE_STATUS_IO_ERROR);
      ok = false;
    }
  }
  if (!ok)"""),
    ("""    if (isProcessing()) {
      ++mImagesCompleted;
      std::clog << "images completed: " << mImagesCompleted << std::endl;
      updateStatus(status);
      if (pEncoder->linesLeftInCurrentImage() != pEncoder->height()) {
        std::cerr << "incomplete or excess scan data" << std::endl;
        mState = aborted;
        mStateReason = PWG_ERRORS_DETECTED;
      }
    }""", """    if (isProcessing()) {
      const bool complete = status == SANE_STATUS_EOF && linesWritten > 0 &&
          pEncoder->linesLeftInCurrentImage() == pEncoder->height();
      if (!complete) {
        std::cerr << "Scan transfer failed: backend status " << status
                  << ", rows received/padded " << linesWritten
                  << " of " << inputHeight << std::endl;
        if (status != SANE_STATUS_EOF)
          updateStatus(status);
        else
          updateStatus(SANE_STATUS_IO_ERROR);
      } else {
        ++mImagesCompleted;
        std::clog << "images completed: " << mImagesCompleted << std::endl;
        updateStatus(status);
      }
    }"""),
])

# SANE can report a successful start and fail its first read (e.g. declining
# the BJNP session). Prime one row before NextDocument sends HTTP 200.
replace("server/scanjob.cpp", [
    ("  std::atomic<bool> mCancelRequested{false};", """  std::atomic<bool> mCancelRequested{false};
  std::vector<char> mFirstRow;"""),
    ("      ok = false;\n    }\n  }\n  if (!ok)", """      ok = false;
    } else {
      mFirstRow.resize(params->bytes_per_line);
      const auto status = mpSession->read(mFirstRow).status();
      if (status != SANE_STATUS_GOOD) {
        if (mCancelRequested || status == SANE_STATUS_CANCELLED) {
          if (!mCancelRequested)
            logScanDiagnostic("MB5000_SCAN_CANCELED");
          std::cerr << "MB5000_SCAN_CANCELED: Scan was canceled before delivering its first image row." << std::endl;
        } else {
          logScanDiagnostic("MB5000_SCAN_UNAVAILABLE");
          std::cerr << "MB5000_SCAN_UNAVAILABLE: Scanner backend returned ["
                    << status << "] before delivering its first image row." << std::endl;
        }
        // A valid ticket can still fail when the device declines a session.
        updateStatus(status == SANE_STATUS_EOF || status == SANE_STATUS_INVAL
                         ? SANE_STATUS_IO_ERROR : status);
        ok = false;
      }
    }
  }
  if (!ok)"""),
    ("  mpSession.reset();\n}", "  mpSession.reset();\n  mFirstRow.clear();\n}"),
    ("      status = mpSession->read(buffer).status();", """      if (!mFirstRow.empty()) {
        buffer.swap(mFirstRow);
        mFirstRow.clear();
        status = SANE_STATUS_GOOD;
      } else {
        status = mpSession->read(buffer).status();
      }"""),
])

# A scan can be canceled after priming but before any encoded bytes reach HTTP.
# Delay sending successful headers until the encoder actually writes the body.
replace("server/server.cpp", [
    ("#include <cstring>", "#include <cstring>\n#include <functional>"),
    ("namespace {\n", """namespace {

class LazyScanBody final : public std::streambuf
{
public:
  explicit LazyScanBody(std::function<std::ostream&()> start)
    : mStart(std::move(start)) {}
  bool started() const { return mOutput != nullptr; }

protected:
  std::streamsize xsputn(const char* data, std::streamsize size) override
  {
    if (size <= 0)
      return 0;
    if (!mOutput)
      mOutput = &mStart();
    return mOutput->rdbuf()->sputn(data, size);
  }

  int_type overflow(int_type value) override
  {
    if (traits_type::eq_int_type(value, traits_type::eof()))
      return traits_type::not_eof(value);
    const char byte = traits_type::to_char_type(value);
    return xsputn(&byte, 1) == 1 ? value : traits_type::eof();
  }

  int sync() override
  {
    return mOutput ? mOutput->rdbuf()->pubsync() : 0;
  }

  pos_type seekoff(off_type offset, std::ios_base::seekdir direction,
                   std::ios_base::openmode mode) override
  {
    if (mOutput)
      return mOutput->rdbuf()->pubseekoff(offset, direction, mode);
    if (offset == 0 && direction == std::ios_base::cur && mode == std::ios_base::out)
      return pos_type(0);  // Encoders such as PDF ask for the initial position.
    return pos_type(off_type(-1));
  }

private:
  std::function<std::ostream&()> mStart;
  std::ostream* mOutput = nullptr;
};
"""),
    ("""          response.setStatus(HttpServer::HTTP_OK);
          response.setHeader(HttpServer::HTTP_HEADER_CONTENT_TYPE, job->documentFormat());
          response.setHeader(HttpServer::HTTP_HEADER_TRANSFER_ENCODING, "chunked");
          job->finishTransfer(response.send());""", """          LazyScanBody body([&]() -> std::ostream& {
            response.setStatus(HttpServer::HTTP_OK);
            response.setHeader(HttpServer::HTTP_HEADER_CONTENT_TYPE, job->documentFormat());
            response.setHeader(HttpServer::HTTP_HEADER_TRANSFER_ENCODING, "chunked");
            return response.send();
          });
          std::ostream output(&body);
          job->finishTransfer(output);
          if (!body.started()) {
            response.setStatus(job->isCancellationRequested()
                ? HttpServer::HTTP_CONFLICT : HttpServer::HTTP_SERVICE_UNAVAILABLE);
            response.send();
          }"""),
    ("""        } else if (job->adfStatus() == SANE_STATUS_NO_DOCS) {""", """        } else if (job->isCancellationRequested()) {
          response.setStatus(HttpServer::HTTP_CONFLICT);
          response.send();
        } else if (job->adfStatus() == SANE_STATUS_NO_DOCS) {"""),
])

# The canceling HTTP thread marks intent before it can acquire the job worker.
# Read that flag when reporting a response raced by cancellation.
replace("server/scanjob.h", [
    ("  ScanJob& cancel();", "  ScanJob& cancel();\n  bool isCancellationRequested() const;"),
])
replace("server/scanjob.cpp", [
    ("ScanJob::State\nScanJob::state() const", """bool
ScanJob::isCancellationRequested() const
{
  return p->mCancelRequested.load();
}

ScanJob::State
ScanJob::state() const"""),
])

# Measure backend setup separately from the first successful image-row read.
# These non-overlapping SANE calls still combine physical motion and network
# I/O as applicable; no names, addresses, scan settings or images are exposed.
replace("server/scanjob.h", [
    ("  bool beginTransfer();", "  bool beginTransfer(std::string* timing = nullptr);"),
])
replace("server/scanjob.cpp", [
    ("#include <mutex>", "#include <mutex>\n#include <chrono>"),
    ("  bool beginTransfer();", "  bool beginTransfer(std::string& timing);"),
    ("ScanJob::beginTransfer()", "ScanJob::beginTransfer(std::string* timing)"),
    ("      result = p->beginTransfer();", "      result = p->beginTransfer(durations);"),
    ("    bool result = false;\n    Private* p = nullptr;\n  } functionCall;", "    bool result = false;\n    std::string durations;\n    Private* p = nullptr;\n  } functionCall;"),
    ("  return functionCall.result;\n}\n\nbool\nScanJob::Private::beginTransfer()", """  if (timing)
    *timing = functionCall.durations;
  return functionCall.result;
}

bool
ScanJob::Private::beginTransfer(std::string& timing)"""),
    ("  bool ok = true;\n  if (!mpSession)", """  const auto clock = std::chrono::steady_clock::now;
  const auto ms = [](auto elapsed) {
    return std::chrono::duration_cast<std::chrono::milliseconds>(elapsed).count();
  };
  const auto opening = clock();
  bool ok = true;
  if (!mpSession)"""),
    ("  startSession();\n  ok = isProcessing();", """  const auto opened = clock();
  startSession();
  const auto started = clock();
  ok = isProcessing();"""),
    ("      const auto status = mpSession->read(mFirstRow).status();", """      const auto status = mpSession->read(mFirstRow).status();
      if (status == SANE_STATUS_GOOD) {
        const auto firstRow = clock();
        timing = "sane-open;dur=" + std::to_string(ms(opened - opening))
            + ", sane-start;dur=" + std::to_string(ms(started - opened))
            + ", sane-first-row;dur=" + std::to_string(ms(firstRow - started));
      }"""),
])
replace("server/server.cpp", [
    ("        if (job->beginTransfer()) {", "        std::string timing;\n        if (job->beginTransfer(&timing)) {"),
    ("            response.setHeader(HttpServer::HTTP_HEADER_TRANSFER_ENCODING, \"chunked\");\n            return response.send();",
     """            response.setHeader(HttpServer::HTTP_HEADER_TRANSFER_ENCODING, "chunked");
            if (!timing.empty())
              response.setHeader("Server-Timing", timing);
            return response.send();"""),
])

# The backend can return IO_ERROR as the user cancels its first read. Treat
# that active job as canceled but never relabel a previously terminal job.
replace("server/scanjob.cpp", [
    ("  mAdfStatus = SANE_STATUS_GOOD;\n  switch (status) {", """  mAdfStatus = SANE_STATUS_GOOD;
  if (mCancelRequested && (mState == pending || mState == processing))
    status = SANE_STATUS_CANCELLED;
  switch (status) {"""),
    ("    case SANE_STATUS_CANCELLED:\n      mState = aborted;", "    case SANE_STATUS_CANCELLED:\n      mState = canceled;"),
])
replace("server/server.cpp", [
    ("response.setStatus(job->isCancellationRequested()\n", "response.setStatus((job->isCancellationRequested() || job->state() == ScanJob::canceled)\n"),
    ("        } else if (job->isCancellationRequested()) {", "        } else if (job->isCancellationRequested() || job->state() == ScanJob::canceled) {"),
])
