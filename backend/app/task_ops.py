"""Общие операции с задачами и клиентами."""

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from . import models


def resolve_order_for_task(
    db: Session, order_id: int | None, *, exclude_task_id: int | None = None
) -> models.Order | None:
    """Проверить существование Order и уникальность привязки Task.order_id."""
    if order_id is None:
        return None
    order = db.query(models.Order).filter(models.Order.id == order_id).first()
    if order is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Заявка не найдена")
    q = db.query(models.Task.id).filter(models.Task.order_id == order_id)
    if exclude_task_id is not None:
        q = q.filter(models.Task.id != exclude_task_id)
    if q.first() is not None:
        raise HTTPException(
            status.HTTP_409_CONFLICT,
            "По этой заявке уже создана задача",
        )
    return order


def purge_task(db: Session, task: models.Task) -> None:
    """Удалить задачу и связанные read-state / внешние ссылки."""
    db.query(models.TaskReadState).filter(
        models.TaskReadState.task_id == task.id
    ).delete(synchronize_session=False)
    db.query(models.AutomationFire).filter(
        models.AutomationFire.task_id == task.id
    ).update({models.AutomationFire.task_id: None}, synchronize_session=False)
    db.query(models.MailMessage).filter(
        models.MailMessage.task_id == task.id
    ).update({models.MailMessage.task_id: None}, synchronize_session=False)
    db.query(models.ChannelConversation).filter(
        models.ChannelConversation.task_id == task.id
    ).update({models.ChannelConversation.task_id: None}, synchronize_session=False)
    task.assignees = []
    task.observers = []
    db.delete(task)


def purge_client(db: Session, client: models.Client) -> None:
    """Отвязать связанные сущности и удалить клиента без нарушения FK."""
    client_id = client.id
    db.query(models.Task).filter(models.Task.client_id == client_id).update(
        {models.Task.client_id: None}, synchronize_session="fetch"
    )
    db.query(models.ChannelConversation).filter(
        models.ChannelConversation.client_id == client_id
    ).update({models.ChannelConversation.client_id: None}, synchronize_session=False)
    db.query(models.MailMessage).filter(
        models.MailMessage.client_id == client_id
    ).update({models.MailMessage.client_id: None}, synchronize_session=False)
    db.query(models.AutomationRule).filter(
        models.AutomationRule.condition_client_id == client_id
    ).update(
        {models.AutomationRule.condition_client_id: None}, synchronize_session=False
    )
    db.query(models.AutomationFire).filter(
        models.AutomationFire.client_id == client_id
    ).delete(synchronize_session=False)
    db.delete(client)
