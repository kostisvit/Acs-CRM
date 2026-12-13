from django.contrib import messages
from django.shortcuts import get_object_or_404, redirect
from django.views.decorators.http import require_POST

from .models import Task


@require_POST
def task_delete(request, pk):
    task = get_object_or_404(Task, pk=pk)
    task.delete()

    messages.success(request, "Η εργασία διαγράφηκε με επιτυχία.")
    return redirect('organizations:task_list')

