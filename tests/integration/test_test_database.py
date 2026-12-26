"""連線歸還連線池時會 rollback；如果兩邊共用同一條連線，這個 rollback 會把背景任務還沒 commit 的寫入一起丟掉"""
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.database.models import BatchJob

BATCH_ID = "test-database-isolation"


def test_closing_one_session_keeps_another_sessions_pending_write(test_engine):
    Session = sessionmaker(autocommit=False, autoflush=False, bind=test_engine)
    worker, request = Session(), Session()
    try:
        worker.add(BatchJob(batch_id=BATCH_ID, status="COMPLETED"))
        worker.flush()

        request.execute(select(BatchJob.batch_id).limit(1)).all()
        request.close()

        worker.commit()
    finally:
        worker.close()
        request.close()

    with Session() as check:
        stored = check.get(BatchJob, BATCH_ID)
        assert stored is not None and stored.status == "COMPLETED"
        check.delete(stored)
        check.commit()
