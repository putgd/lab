// Private replay of 3ae60a5's malformedResultsSettleOnce(early-exit).
#include "fixtures/Waits.h"
#include "platform/x11/CaptureProcessController.h"
#include <QJsonArray>

class CaptureEarlyExit final : public QObject {
    Q_OBJECT
private slots:
    void earlyExitSettlesOnce() {
        const QJsonArray bounds{0, 0, 640, 480};
        const QJsonObject monitor{{"identity", "monitor"}, {"native", bounds}, {"rotation", 1}};
        const QJsonObject layout{{"outputs", QJsonArray{monitor}}, {"configuration", "1"},
                                 {"root", bounds}, {"scale", QString(64, 'a')}};
        const QJsonObject snapshot{{"schemaVersion", 1}, {"action", "desktop"}, {"window", "0"},
                                   {"windowRect", QJsonArray{}}, {"area", QJsonArray{}},
                                   {"selection", QJsonArray{}}, {"selectionLayout", QJsonArray{}},
                                   {"layout", layout}};
        QVERIFY(qputenv("PUTGD_TEST_CAPTURE_MODE", "early-exit"));
        int callbacks = 0;
        putgd::Error error;
        putgd::CaptureProcessController controller("/stress/test_capture_helper_fixture");
        controller.start(snapshot, {}, [&](putgd::PayloadResult result) {
            error = result.error;
            ++callbacks;
        });
        PUTGD_COMPARE_STEADY(callbacks, 1, 20);
        QVERIFY(error);
        QVERIFY(!controller.busy());
        const auto check = error.details["check"].toString();
        // In particular, artifact_identity failed the original weekly check.
        QVERIFY(check == "helper_exit" || check == "begin_send");
        const auto exit = controller.diagnostics()["lastExit"].toObject();
        QVERIFY(exit["processId"].toInteger() > 0);
        if (check == "helper_exit") {
            // A broken helper or a rejected bootstrap cannot stand in for quit().
            QCOMPARE(exit["status"].toString(), QString("normal"));
            QCOMPARE(exit["code"].toInt(-1), 0);
        }
    }
};
QTEST_GUILESS_MAIN(CaptureEarlyExit)
#include "test_capture_early_exit.moc"
